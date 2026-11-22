"""Vector + hybrid retrieval: isolation, deletion, versioning, snapshots, RRF.

Most tests use the deterministic HashEmbedder (fast, no model download). The
last test uses the real local e5 model and is skipped when it is not downloaded.
"""
import psycopg
import pytest

from genesis import deletion, embeddings, importer, search
from genesis.demo import BUSINESS_WS, FIXTURES_DIR, PERSONAL_WS
from genesis.search import _VECTOR_SQL, Hit, rrf_fuse

VECTOR_STRATEGIES = ["vector", "hybrid"]


def _s(conn, ids, who, ws, q, strategy, emb, **kw):
    return search.search(conn, ids[who], ids[ws], q, strategy=strategy, embedder=emb, **kw)


def test_every_current_chunk_is_embedded_once(conn, vcorpus, hash_embedder):
    counts = conn.execute(
        "SELECT (SELECT count(*) FROM chunks) AS chunks,"
        " (SELECT count(*) FROM chunk_embeddings WHERE model_id = %s) AS emb,"
        " (SELECT count(*) FROM chunk_embeddings e JOIN chunks c ON c.id = e.chunk_id"
        "   WHERE e.workspace_id <> c.workspace_id) AS mismatched",
        (hash_embedder.model_id,)).fetchone()
    assert counts["chunks"] == counts["emb"] > 0 and counts["mismatched"] == 0
    assert embeddings.embed_pending(conn, hash_embedder) == 0  # idempotent


@pytest.mark.parametrize("strategy", VECTOR_STRATEGIES)
def test_vector_search_stays_inside_workspace(conn, vcorpus, hash_embedder, strategy):
    """A vector search always returns *something*; it must still be own-workspace only."""
    for ws, prefix in ((PERSONAL_WS, "fixture://personal/"), (BUSINESS_WS, "fixture://business/")):
        res = _s(conn, vcorpus, "alice", ws, "김치찌개 coffee 배송 pricing 러닝", strategy, hash_embedder,
                 top_k=50)
        assert res.status == "ok"
        assert all(u.startswith(prefix) for u in res.ranked_documents())


@pytest.mark.parametrize("strategy", VECTOR_STRATEGIES)
@pytest.mark.parametrize("who", ["bob", "carol"])
def test_vector_non_member_forbidden(conn, vcorpus, hash_embedder, strategy, who):
    res = _s(conn, vcorpus, who, PERSONAL_WS, "coffee", strategy, hash_embedder)
    assert res.status == "forbidden" and res.hits == []


def test_vector_sql_enforces_membership_without_python_precheck(conn, vcorpus, hash_embedder):
    qvec = embeddings.to_pgvector(hash_embedder.embed_query("coffee"))
    for who in ("bob", "carol"):
        rows = conn.execute(_VECTOR_SQL, {"principal": vcorpus[who], "workspace": vcorpus[PERSONAL_WS],
                                          "k": 50, "qvec": qvec, "model": hash_embedder.model_id}).fetchall()
        assert rows == []
    conn.rollback()


def test_embedding_cannot_claim_another_workspace(conn, vcorpus, hash_embedder):
    """Composite FK (chunk_id, workspace_id) → chunks: no cross-workspace embedding rows."""
    chunk = conn.execute("SELECT id FROM chunks WHERE workspace_id = %s LIMIT 1",
                         (vcorpus[PERSONAL_WS],)).fetchone()["id"]
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute("INSERT INTO chunk_embeddings (chunk_id, workspace_id, model_id, model_version, embedding)"
                     " VALUES (%s, %s, 'other', '1', %s::vector)",
                     (chunk, vcorpus[BUSINESS_WS], embeddings.to_pgvector([0.0] * 768)))
    conn.rollback()


@pytest.mark.parametrize("strategy", VECTOR_STRATEGIES)
def test_deleted_document_not_returned_by_vector_or_hybrid(conn, vcorpus, hash_embedder, strategy):
    alice, ws = vcorpus["alice"], vcorpus[PERSONAL_WS]
    doc = search.search(conn, alice, ws, "김치찌개").hits[0].document_id
    deletion.request_document_deletion(conn, alice, doc)
    # before the purge job: embeddings still exist but must not be visible
    assert conn.execute("SELECT count(*) AS n FROM chunk_embeddings e JOIN chunks c ON c.id = e.chunk_id"
                        " WHERE c.document_id = %s", (doc,)).fetchone()["n"] > 0
    res = _s(conn, vcorpus, "alice", PERSONAL_WS, "김치찌개 두부 멸치 육수", strategy, hash_embedder, top_k=50)
    assert doc not in {h.document_id for h in res.hits}


def test_deletion_job_purges_embeddings_and_snapshots(conn, vcorpus, hash_embedder):
    alice, ws = vcorpus["alice"], vcorpus[PERSONAL_WS]
    res = _s(conn, vcorpus, "alice", PERSONAL_WS, "김치찌개 레시피", "hybrid", hash_embedder)
    doc = res.hits[0].document_id
    assert conn.execute("SELECT count(*) AS n FROM retrieval_snapshots WHERE document_id = %s",
                        (doc,)).fetchone()["n"] >= 1
    deletion.request_document_deletion(conn, alice, doc)
    done = deletion.process_deletion_jobs(conn)
    assert done[0]["embeddings_deleted"] >= 1 and done[0]["snapshot_rows_deleted"] >= 1
    left = conn.execute(
        "SELECT (SELECT count(*) FROM retrieval_snapshots WHERE document_id = %(d)s) AS snaps,"
        " (SELECT count(*) FROM chunk_embeddings e WHERE NOT EXISTS"
        "   (SELECT 1 FROM chunks c WHERE c.id = e.chunk_id)) AS orphans", {"d": doc}).fetchone()
    assert left == {"snaps": 0, "orphans": 0}
    res = _s(conn, vcorpus, "alice", PERSONAL_WS, "김치찌개 레시피", "vector", hash_embedder, top_k=50)
    assert doc not in {h.document_id for h in res.hits}


def test_new_version_is_embedded_and_old_version_invisible(conn, world, hash_embedder, tmp_path):
    alice, ws = world["alice"], world[PERSONAL_WS]
    note = tmp_path / "coffee.md"
    note.write_text((FIXTURES_DIR / "personal" / "coffee-brewing-notes.md").read_text(encoding="utf-8"),
                    encoding="utf-8")
    v1 = importer.import_file(conn, alice, ws, note)
    embeddings.embed_pending(conn, hash_embedder)
    note.write_text(note.read_text(encoding="utf-8") + "\n## Kenya\nKenya beans need a finer grind.\n",
                    encoding="utf-8")
    v2 = importer.import_file(conn, alice, ws, note)
    assert embeddings.embed_pending(conn, hash_embedder) == v2.chunk_count
    res = search.search(conn, alice, ws, "Kenya finer grind", strategy="vector",
                        embedder=hash_embedder, top_k=50)
    assert {h.version_id for h in res.hits} == {v2.version_id} != {v1.version_id}


def test_hybrid_snapshot_records_component_ranks(conn, vcorpus, hash_embedder):
    res = _s(conn, vcorpus, "alice", BUSINESS_WS, "pricing experiment", "hybrid", hash_embedder, top_k=5)
    snaps = conn.execute("SELECT * FROM retrieval_snapshots WHERE retrieval_run_id = %s ORDER BY rank",
                         (res.run_id,)).fetchall()
    assert [str(s["chunk_id"]) for s in snaps] == [h.chunk_id for h in res.hits]
    top = snaps[0]
    assert top["lexical_rank"] is not None and top["vector_rank"] is not None
    run = conn.execute("SELECT strategy, model_id, params_json FROM retrieval_runs WHERE id = %s",
                       (res.run_id,)).fetchone()
    assert run["strategy"] == "hybrid_rrf_v1" and run["model_id"] == hash_embedder.model_id
    assert run["params_json"]["rrf_k"] == 60


def test_min_similarity_lets_vector_abstain(conn, vcorpus, hash_embedder):
    res = _s(conn, vcorpus, "alice", PERSONAL_WS, "coffee", "vector", hash_embedder, min_similarity=1.01)
    assert res.status == "no_results"
    # hybrid with nothing lexical and nothing above threshold also abstains
    res = _s(conn, vcorpus, "alice", PERSONAL_WS, "화성 탐사 로켓", "hybrid", hash_embedder, min_similarity=1.01)
    assert res.status == "no_results"


def test_rrf_fuse_rewards_agreement():
    def h(cid):
        return Hit(cid, "d", "v", "t", "u", 0, 0, 1, "x", 0.0)
    lex = [h("a"), h("b"), h("c")]
    vec = [h("c"), h("a"), h("d")]
    fused = rrf_fuse([lex, vec], k=60)
    assert [x.chunk_id for x in fused][:2] == ["a", "c"]
    assert fused[0].score == pytest.approx(1 / 61 + 1 / 62)


@pytest.mark.model
@pytest.mark.skipif(not embeddings.model_available(), reason="e5 model not downloaded")
def test_real_model_bridges_korean_query_to_english_note(conn, world):
    emb = embeddings.default_embedder()
    alice, ws = world["alice"], world[PERSONAL_WS]
    importer.import_tree(conn, alice, ws, FIXTURES_DIR / "personal", uri_prefix="fixture://personal/")
    embeddings.embed_pending(conn, emb)
    assert search.search(conn, alice, ws, "커피 내릴 때 물 온도").status in ("no_results", "ok")
    res = search.search(conn, alice, ws, "커피 내릴 때 물 온도", strategy="hybrid", embedder=emb)
    assert "fixture://personal/coffee-brewing-notes.md" in res.ranked_documents()[:3]
