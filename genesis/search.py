"""Lexical (PostgreSQL full-text) baseline retriever.

ACL is enforced *inside* the SQL (membership join + workspace predicate), not by
filtering rows afterwards, and only the current version of non-deleted
documents from consented sources is visible.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import psycopg
from psycopg import sql

from . import acl, textproc

STRATEGY = "lexical_pg_fts_v1"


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


@dataclass
class SearchResult:
    status: str  # ok | no_results | no_terms | forbidden
    hits: list[Hit] = field(default_factory=list)
    latency_ms: float = 0.0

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


_SEARCH_SQL = """
WITH q AS (SELECT {tsquery} AS query)
SELECT c.id AS chunk_id, c.document_id, c.version_id, d.title, s.canonical_uri,
       c.ordinal, c.char_start, c.char_end, c.text,
       ts_rank(c.fts, q.query) AS score
FROM q
JOIN chunks c ON c.fts @@ q.query
JOIN documents d ON d.id = c.document_id
                AND d.workspace_id = c.workspace_id
                AND d.current_version_id = c.version_id
                AND d.deleted_at IS NULL
JOIN sources s ON s.id = d.source_id AND s.consent_state = 'granted'
JOIN workspace_memberships m ON m.workspace_id = c.workspace_id
                            AND m.principal_id = %(principal)s
WHERE c.workspace_id = %(workspace)s
ORDER BY score DESC, c.id
LIMIT %(k)s
"""


def search(conn: psycopg.Connection, principal: str, ws_id: str, query: str,
           top_k: int = 10, log: bool = True) -> SearchResult:
    t0 = time.perf_counter()
    if acl.role_of(conn, ws_id, principal) not in acl.READ_ROLES:
        result = SearchResult("forbidden")
    else:
        latin, hangul = textproc.query_terms(query)
        tsq = _tsquery(latin, hangul)
        if tsq is None:
            result = SearchResult("no_terms")
        else:
            rows = conn.execute(
                sql.SQL(_SEARCH_SQL).format(tsquery=tsq),
                {"principal": principal, "workspace": ws_id, "k": top_k},
            ).fetchall()
            hits = [Hit(str(r["chunk_id"]), str(r["document_id"]), str(r["version_id"]),
                        r["title"], r["canonical_uri"], r["ordinal"], r["char_start"],
                        r["char_end"], r["text"], float(r["score"])) for r in rows]
            result = SearchResult("ok" if hits else "no_results", hits)
    result.latency_ms = (time.perf_counter() - t0) * 1000
    if log:
        conn.execute(
            "INSERT INTO retrieval_runs (workspace_id, principal_id, query_hash, strategy, top_k,"
            " status, result_chunk_ids, latency_ms) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (ws_id, principal, textproc.sha256(query), STRATEGY, top_k, result.status,
             [h.chunk_id for h in result.hits], result.latency_ms),
        )
    conn.commit()
    return result
