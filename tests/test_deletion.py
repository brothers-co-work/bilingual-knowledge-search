"""Deletion propagation (plan W2 exit '삭제 확인', §1 '삭제 전파')."""
from genesis import deletion, importer, search
from genesis.demo import FIXTURES_DIR, PERSONAL_WS


def _doc_for(conn, corpus, query):
    return search.search(conn, corpus["alice"], corpus[PERSONAL_WS], query).hits[0].document_id


def test_deleted_document_disappears_from_search_immediately(conn, corpus):
    alice, ws = corpus["alice"], corpus[PERSONAL_WS]
    doc = _doc_for(conn, corpus, "김치찌개")
    job = deletion.request_document_deletion(conn, alice, doc)

    res = search.search(conn, alice, ws, "김치찌개 두부 멸치 육수")
    assert doc not in {h.document_id for h in res.hits}
    status = conn.execute("SELECT status, scope FROM deletion_jobs WHERE id = %s", (job,)).fetchone()
    assert status["status"] == "pending" and "search_index" in status["scope"]


def test_deletion_job_purges_chunks_and_versions(conn, corpus):
    alice, ws = corpus["alice"], corpus[PERSONAL_WS]
    doc = _doc_for(conn, corpus, "김치찌개")
    job = deletion.request_document_deletion(conn, alice, doc)
    done = deletion.process_deletion_jobs(conn)

    assert [d["job_id"] for d in done] == [job]
    assert done[0]["chunks_deleted"] >= 1 and done[0]["versions_deleted"] == 1
    left = conn.execute(
        "SELECT (SELECT count(*) FROM chunks WHERE document_id = %(d)s) AS chunks,"
        " (SELECT count(*) FROM document_versions WHERE document_id = %(d)s) AS versions,"
        " (SELECT title FROM documents WHERE id = %(d)s) AS title", {"d": doc}).fetchone()
    assert left == {"chunks": 0, "versions": 0, "title": None}
    row = conn.execute("SELECT status, completed_at FROM deletion_jobs WHERE id = %s", (job,)).fetchone()
    assert row["status"] == "completed" and row["completed_at"] is not None
    assert search.search(conn, alice, ws, "김치찌개").status == "no_results"
    # other documents are untouched
    assert search.search(conn, alice, ws, "coffee").status == "ok"


def test_delete_request_is_idempotent(conn, corpus):
    doc = _doc_for(conn, corpus, "coffee")
    j1 = deletion.request_document_deletion(conn, corpus["alice"], doc)
    j2 = deletion.request_document_deletion(conn, corpus["alice"], doc)
    assert j1 == j2
    assert conn.execute("SELECT count(*) AS n FROM deletion_jobs").fetchone()["n"] == 1


def test_reimport_after_deletion_creates_fresh_document(conn, corpus):
    alice, ws = corpus["alice"], corpus[PERSONAL_WS]
    old = _doc_for(conn, corpus, "coffee")
    deletion.request_document_deletion(conn, alice, old)
    deletion.process_deletion_jobs(conn)
    res = importer.import_file(conn, alice, ws, FIXTURES_DIR / "personal" / "coffee-brewing-notes.md",
                               canonical_uri="fixture://personal/coffee-brewing-notes.md")
    assert res.action == "created" and res.document_id != old
    assert search.search(conn, alice, ws, "coffee").ranked_documents() == [
        "fixture://personal/coffee-brewing-notes.md"]
