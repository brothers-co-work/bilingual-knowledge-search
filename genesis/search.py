"""Retrievers: lexical (PostgreSQL FTS), vector (pgvector cosine), hybrid (RRF).

ACL is enforced *inside* every SQL query (membership join + workspace predicate),
not by filtering rows afterwards, and only the current version of non-deleted
documents from consented sources is visible. Hybrid fuses two ACL-filtered lists,
so it cannot see anything either component could not.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from . import acl, textproc
from .embeddings import Embedder, to_pgvector

STRATEGIES = {
    "lexical": "lexical_pg_fts_v1",
    "vector": "vector_cosine_v1",
    "hybrid": "hybrid_rrf_v1",
}
STRATEGY = STRATEGIES["lexical"]  # backwards-compatible name
DEFAULT_RRF_K = 60
DEFAULT_CANDIDATES = 50


@dataclass
class Hit:
    chunk_id: str
    document_id: str
    version_id: str
    title: str
    canonical_uri: str
    ordinal: int
    char_start: int
    char_end: int
    text: str
    score: float
    lexical_rank: int | None = None
    vector_rank: int | None = None
    vector_similarity: float | None = None


@dataclass
class SearchResult:
    status: str  # ok | no_results | no_terms | forbidden
    hits: list[Hit] = field(default_factory=list)
    latency_ms: float = 0.0
    strategy: str = STRATEGY
    run_id: int | None = None

    def ranked_documents(self) -> list[str]:
        """Canonical URIs in rank order, one entry per document."""
        return list(dict.fromkeys(h.canonical_uri for h in self.hits))


def _tsquery(latin: list[str], hangul: list[str]) -> sql.Composable | None:
    parts: list[sql.Composable] = []
    if latin:
        parts.append(sql.SQL("to_tsquery('english', {})").format(sql.Literal(" | ".join(latin))))
    if hangul:
        parts.append(sql.SQL("to_tsquery('simple', {})").format(sql.Literal(" | ".join(hangul))))
    if not parts:
        return None
    return sql.SQL(" || ").join(parts)


# Shared visibility rules. Every retriever must use exactly these joins.
_VISIBLE = """
JOIN documents d ON d.id = c.document_id
                AND d.workspace_id = c.workspace_id
                AND d.current_version_id = c.version_id
                AND d.deleted_at IS NULL
JOIN sources s ON s.id = d.source_id AND s.consent_state = 'granted'
JOIN workspace_memberships m ON m.workspace_id = c.workspace_id
                            AND m.principal_id = %(principal)s
"""

_COLUMNS = """c.id AS chunk_id, c.document_id, c.version_id, d.title, s.canonical_uri,
       c.ordinal, c.char_start, c.char_end, c.text"""

_SEARCH_SQL = f"""
WITH q AS (SELECT {{tsquery}} AS query)
SELECT {_COLUMNS}, ts_rank(c.fts, q.query) AS score
FROM q
JOIN chunks c ON c.fts @@ q.query
{_VISIBLE}
WHERE c.workspace_id = %(workspace)s
ORDER BY score DESC, c.id
LIMIT %(k)s
"""

_VECTOR_SQL = f"""
SELECT {_COLUMNS}, 1 - (e.embedding <=> %(qvec)s::vector) AS score
FROM chunk_embeddings e
JOIN chunks c ON c.id = e.chunk_id AND c.workspace_id = e.workspace_id
{_VISIBLE}
WHERE e.workspace_id = %(workspace)s AND c.workspace_id = %(workspace)s
  AND e.model_id = %(model)s
ORDER BY e.embedding <=> %(qvec)s::vector, c.id
LIMIT %(k)s
"""


def _hit(r: dict) -> Hit:
    return Hit(str(r["chunk_id"]), str(r["document_id"]), str(r["version_id"]), r["title"],
               r["canonical_uri"], r["ordinal"], r["char_start"], r["char_end"], r["text"],
               float(r["score"]))


def lexical_hits(conn, principal: str, ws_id: str, query: str, limit: int) -> list[Hit] | None:
    """None means the query had no indexable terms."""
    tsq = _tsquery(*textproc.query_terms(query))
    if tsq is None:
        return None
    rows = conn.execute(sql.SQL(_SEARCH_SQL).format(tsquery=tsq),
                        {"principal": principal, "workspace": ws_id, "k": limit}).fetchall()
    hits = [_hit(r) for r in rows]
    for i, h in enumerate(hits, 1):
        h.lexical_rank = i
    return hits


def vector_hits(conn, principal: str, ws_id: str, query: str, limit: int,
                embedder: Embedder) -> list[Hit]:
    qvec = to_pgvector(embedder.embed_query(query))
    # HNSW + WHERE filters: let pgvector keep scanning until `limit` rows pass the filters
    conn.execute("SET LOCAL hnsw.iterative_scan = 'relaxed_order'")
    rows = conn.execute(_VECTOR_SQL, {"principal": principal, "workspace": ws_id, "k": limit,
                                      "qvec": qvec, "model": embedder.model_id}).fetchall()
    hits = sorted((_hit(r) for r in rows), key=lambda h: (-h.score, h.chunk_id))
    for i, h in enumerate(hits, 1):
        h.vector_rank, h.vector_similarity = i, h.score
    return hits


def rrf_fuse(lists: list[list[Hit]], k: int = DEFAULT_RRF_K) -> list[Hit]:
    """Reciprocal rank fusion: score(chunk) = Σ 1 / (k + rank_in_list)."""
    fused: dict[str, Hit] = {}
    scores: dict[str, float] = {}
    for hits in lists:
        for rank, h in enumerate(hits, 1):
            scores[h.chunk_id] = scores.get(h.chunk_id, 0.0) + 1.0 / (k + rank)
            base = fused.setdefault(h.chunk_id, h)
            base.lexical_rank = base.lexical_rank or h.lexical_rank
            base.vector_rank = base.vector_rank or h.vector_rank
            if h.vector_similarity is not None:
                base.vector_similarity = h.vector_similarity
    out = sorted(fused.values(), key=lambda h: (-scores[h.chunk_id], h.chunk_id))
    for h in out:
        h.score = scores[h.chunk_id]
    return out


def search(conn: psycopg.Connection, principal: str, ws_id: str, query: str,
           top_k: int = 10, log: bool = True, strategy: str = "lexical",
           embedder: Embedder | None = None, min_similarity: float | None = None,
           candidates: int = DEFAULT_CANDIDATES, rrf_k: int = DEFAULT_RRF_K) -> SearchResult:
    """`min_similarity` drops vector candidates below that cosine similarity (abstain knob)."""
    if strategy not in STRATEGIES:
        raise ValueError(f"unknown strategy {strategy!r}")
    if strategy != "lexical" and embedder is None:
        raise ValueError(f"strategy {strategy!r} needs an embedder")
    t0 = time.perf_counter()
    try:
        if acl.role_of(conn, ws_id, principal) not in acl.READ_ROLES:
            result = SearchResult("forbidden")
        else:
            def vec(limit):
                hits = vector_hits(conn, principal, ws_id, query, limit, embedder)
                if min_similarity is not None:
                    hits = [h for h in hits if h.score >= min_similarity]
                return hits

            if strategy == "lexical":
                lex = lexical_hits(conn, principal, ws_id, query, top_k)
                result = (SearchResult("no_terms") if lex is None
                          else SearchResult("ok" if lex else "no_results", lex))
            elif strategy == "vector":
                hits = vec(top_k)
                result = SearchResult("ok" if hits else "no_results", hits)
            else:
                lex = lexical_hits(conn, principal, ws_id, query, candidates) or []
                hits = rrf_fuse([lex, vec(candidates)], rrf_k)[:top_k]
                result = SearchResult("ok" if hits else "no_results", hits)
        result.strategy = STRATEGIES[strategy]
        result.latency_ms = (time.perf_counter() - t0) * 1000
        if log:
            _log(conn, principal, ws_id, query, top_k, result, embedder, strategy,
                 {"min_similarity": min_similarity, "candidates": candidates, "rrf_k": rrf_k})
        conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise


def _log(conn, principal, ws_id, query, top_k, result: SearchResult, embedder, strategy, params):
    row = conn.execute(
        "INSERT INTO retrieval_runs (workspace_id, principal_id, query_hash, strategy, top_k,"
        " status, result_chunk_ids, latency_ms, model_id, params_json)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (ws_id, principal, textproc.sha256(query), result.strategy, top_k, result.status,
         [h.chunk_id for h in result.hits], result.latency_ms,
         embedder.model_id if (embedder and strategy != "lexical") else None,
         Jsonb(params if strategy != "lexical" else {})),
    ).fetchone()
    result.run_id = row["id"]
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO retrieval_snapshots (retrieval_run_id, rank, chunk_id, document_id,"
            " version_id, score, lexical_rank, vector_rank, vector_similarity)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            [(row["id"], i, h.chunk_id, h.document_id, h.version_id, h.score, h.lexical_rank,
              h.vector_rank, h.vector_similarity) for i, h in enumerate(result.hits, 1)],
        )
