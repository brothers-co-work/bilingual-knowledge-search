"""W6 — explicit, approval-based memory (plan §4, §6).

Lifecycle:
    propose ──► proposed ──review(approve)──► active ──edit──► active (revision+1)
                   │                            │  └─archive─► archived
                   └─review(reject)─► rejected  └─TTL──────► expired
    approve while another *different* active memory has the same subject_key
        ──► both needs_review  (never "latest wins"; a human calls resolve())
    delete ──► rows gone (items, versions, sources) + completed deletion_jobs record

Rules enforced here *and* in the schema where possible:
  * nothing is active without a human review (CHECK + review() is the only path)
  * at most one active memory per (workspace, subject) (partial unique index)
  * sources must be live documents of the same workspace (composite FK + check)
  * working_context always has a TTL; expired memories are never recalled,
    even before expire_due() has run
  * sensitive/personal type is refused by default; secrets/PII and
    instruction-like text are refused; model proposals must cite a source
  * every change appends a memory_versions row (audit trail)
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timedelta, timezone

import psycopg
from psycopg.types.json import Jsonb

from . import acl, textproc
from .answer import is_instruction_like

TYPES = ("stable_preference", "project_decision", "working_context")
REFUSED_TYPES = ("sensitive", "sensitive_personal", "personal")
DEFAULT_CONTEXT_TTL = timedelta(days=14)
MAX_CONTEXT_TTL = timedelta(days=90)
_SUBJECT_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


class MemoryRejected(Exception):
    """The proposal or change violates a memory rule; nothing was stored."""


class MemoryStateError(Exception):
    """The requested transition is not allowed from the memory's current status."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _norm(statement: str) -> str:
    return " ".join(unicodedata.normalize("NFC", statement).split())


def _version(conn, memory_id, change_kind, editor, note=None) -> None:
    conn.execute(
        "INSERT INTO memory_versions (memory_id, seq, revision, statement, status, change_kind, editor, note)"
        " SELECT id, COALESCE((SELECT max(seq) FROM memory_versions WHERE memory_id = m.id), 0) + 1,"
        "        revision, statement, status, %s, %s, %s FROM memory_items m WHERE id = %s",
        (change_kind, editor, note, memory_id),
    )


def _check_text(statement: str) -> str:
    s = _norm(statement)
    if not s:
        raise MemoryRejected("empty statement")
    secrets = textproc.find_secrets(s)
    if secrets:
        raise MemoryRejected("possible secret/PII: " + ",".join(secrets))
    if is_instruction_like(s):
        raise MemoryRejected("instruction-like text is data, not a memory")
    return s


def _check_sources(conn, ws_id: str, sources: list[str]) -> list[str]:
    if not sources:
        return []
    rows = conn.execute(
        "SELECT id FROM documents WHERE id = ANY(%s::uuid[]) AND workspace_id = %s AND deleted_at IS NULL",
        (list(sources), ws_id),
    ).fetchall()
    found = {str(r["id"]) for r in rows}
    missing = [s for s in sources if str(s) not in found]
    if missing:
        raise MemoryRejected(f"source(s) not found in this workspace: {missing}")
    return sorted(found)


def _load(conn, memory_id: str, lock: bool = True) -> dict:
    row = conn.execute("SELECT * FROM memory_items WHERE id = %s" + (" FOR UPDATE" if lock else ""),
                       (memory_id,)).fetchone()
    if not row:
        raise acl.NotFound(f"memory {memory_id}")
    return row


def _tx(fn):
    def wrapper(conn, *a, **kw):
        try:
            out = fn(conn, *a, **kw)
            conn.commit()
            return out
        except Exception:
            conn.rollback()
            raise
    wrapper.__name__, wrapper.__doc__ = fn.__name__, fn.__doc__
    return wrapper


# ------------------------------------------------------------------ lifecycle

@_tx
def propose(conn: psycopg.Connection, principal: str, ws_id: str, type: str, subject_key: str,
            statement: str, sources: list[str] | None = None, ttl: timedelta | None = None,
            proposer_kind: str = "user", confidence: str = "uncertain", now: datetime | None = None) -> str:
    """Create a *proposed* memory. It is not recalled until a human approves it."""
    acl.require_role(conn, ws_id, principal, acl.WRITE_ROLES)
    if type in REFUSED_TYPES:
        raise MemoryRejected("sensitive/personal memories are not stored (plan §4: default no-store)")
    if type not in TYPES:
        raise MemoryRejected(f"unknown memory type {type!r}")
    if not _SUBJECT_RE.match(subject_key or ""):
        raise MemoryRejected("subject_key must be lowercase [a-z0-9._-]")
    s = _check_text(statement)
    srcs = _check_sources(conn, ws_id, sources or [])
    if type == "project_decision" and not srcs:
        raise MemoryRejected("a project decision needs at least one source document")
    if proposer_kind == "model" and not srcs:
        raise MemoryRejected("model-proposed memories must cite a source (no unsupported inference)")
    now = now or _now()
    if type == "working_context":
        ttl = ttl or DEFAULT_CONTEXT_TTL
        if ttl > MAX_CONTEXT_TTL:
            raise MemoryRejected("working context TTL may not exceed 90 days")
    expires_at = now + ttl if ttl else None
    row = conn.execute(
        "INSERT INTO memory_items (workspace_id, type, subject_key, statement, proposer_kind, proposed_by,"
        " confidence_label, expires_at, created_at, updated_at) VALUES"
        " (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (ws_id, type, subject_key, s, proposer_kind, principal, confidence, expires_at, now, now),
    ).fetchone()
    mid = str(row["id"])
    for d in srcs:
        conn.execute("INSERT INTO memory_sources (memory_id, workspace_id, document_id) VALUES (%s, %s, %s)",
                     (mid, ws_id, d))
    _version(conn, mid, "proposed", principal)
    return mid


@_tx
def review(conn: psycopg.Connection, principal: str, memory_id: str, approve: bool,
           note: str | None = None, now: datetime | None = None) -> str:
    """Human decision on a proposal. Returns the resulting status."""
    m = _load(conn, memory_id)
    acl.require_role(conn, str(m["workspace_id"]), principal, acl.WRITE_ROLES)
    if m["status"] != "proposed":
        raise MemoryStateError(f"only proposed memories can be reviewed (status={m['status']})")
    now = now or _now()

    def set_status(mid, status, kind, n=note):
        conn.execute("UPDATE memory_items SET status = %s, reviewed_by = %s, reviewed_at = %s,"
                     " review_note = %s, updated_at = %s WHERE id = %s",
                     (status, principal, now, n, now, mid))
        _version(conn, mid, kind, principal, n)

    if not approve:
        set_status(memory_id, "rejected", "rejected")
        return "rejected"
    if m["expires_at"] is not None and m["expires_at"] <= now:
        set_status(memory_id, "expired", "expired", "expired before approval")
        return "expired"
    rivals = conn.execute(
        "SELECT id, statement, status FROM memory_items WHERE workspace_id = %s AND subject_key = %s"
        " AND id <> %s AND status IN ('active', 'needs_review') FOR UPDATE",
        (m["workspace_id"], m["subject_key"], memory_id),
    ).fetchall()
    if any(r["status"] == "active" and _norm(r["statement"]) == _norm(m["statement"]) for r in rivals):
        set_status(memory_id, "archived", "duplicate", "same statement already active")
        return "archived"
    if rivals:
        msg = "conflicts with " + ", ".join(str(r["id"]) for r in rivals)
        set_status(memory_id, "needs_review", "conflict", msg)
        for r in rivals:
            if r["status"] == "active":
                conn.execute("UPDATE memory_items SET status = 'needs_review', updated_at = %s WHERE id = %s",
                             (now, r["id"]))
                _version(conn, r["id"], "conflict", principal, f"conflicts with {memory_id}")
        return "needs_review"
    set_status(memory_id, "active", "approved")
    return "active"


@_tx
def resolve(conn: psycopg.Connection, principal: str, keep_id: str, note: str | None = None,
            now: datetime | None = None) -> list[str]:
    """Human resolution of a conflict: keep one memory, archive the others of that subject."""
    m = _load(conn, keep_id)
    acl.require_role(conn, str(m["workspace_id"]), principal, acl.WRITE_ROLES)
    if m["status"] not in ("needs_review", "active"):
        raise MemoryStateError(f"cannot resolve from status {m['status']}")
    now = now or _now()
    if m["expires_at"] is not None and m["expires_at"] <= now:
        raise MemoryStateError("the memory to keep has expired")
    others = conn.execute(
        "SELECT id FROM memory_items WHERE workspace_id = %s AND subject_key = %s AND id <> %s"
        " AND status IN ('active', 'needs_review') FOR UPDATE",
        (m["workspace_id"], m["subject_key"], keep_id),
    ).fetchall()
    for r in others:
        conn.execute("UPDATE memory_items SET status = 'archived', updated_at = %s WHERE id = %s", (now, r["id"]))
        _version(conn, r["id"], "archived", principal, f"superseded by {keep_id}")
    conn.execute("UPDATE memory_items SET status = 'active', reviewed_by = %s, reviewed_at = %s,"
                 " review_note = %s, updated_at = %s WHERE id = %s", (principal, now, note, now, keep_id))
    _version(conn, keep_id, "resolved", principal, note)
    return [str(r["id"]) for r in others]


@_tx
def edit(conn: psycopg.Connection, principal: str, memory_id: str, statement: str,
         now: datetime | None = None) -> int:
    """Human edit; bumps revision and keeps the old text in memory_versions."""
    m = _load(conn, memory_id)
    acl.require_role(conn, str(m["workspace_id"]), principal, acl.WRITE_ROLES)
    if m["status"] not in ("proposed", "active", "needs_review"):
        raise MemoryStateError(f"cannot edit a memory in status {m['status']}")
    s = _check_text(statement)
    now = now or _now()
    row = conn.execute("UPDATE memory_items SET statement = %s, revision = revision + 1, updated_at = %s"
                       " WHERE id = %s RETURNING revision", (s, now, memory_id)).fetchone()
    _version(conn, memory_id, "edited", principal)
    return row["revision"]


@_tx
def archive(conn: psycopg.Connection, principal: str, memory_id: str, now: datetime | None = None) -> None:
    m = _load(conn, memory_id)
    acl.require_role(conn, str(m["workspace_id"]), principal, acl.WRITE_ROLES)
    if m["status"] in ("archived", "rejected"):
        return
    conn.execute("UPDATE memory_items SET status = 'archived', updated_at = %s WHERE id = %s",
                 (now or _now(), memory_id))
    _version(conn, memory_id, "archived", principal)


@_tx
def delete(conn: psycopg.Connection, principal: str, memory_id: str) -> str:
    """Hard delete: the memory, its full history and its source links. Returns the deletion job id."""
    m = _load(conn, memory_id)
    acl.require_role(conn, str(m["workspace_id"]), principal, acl.WRITE_ROLES)
    versions = conn.execute("DELETE FROM memory_versions WHERE memory_id = %s", (memory_id,)).rowcount
    sources = conn.execute("DELETE FROM memory_sources WHERE memory_id = %s", (memory_id,)).rowcount
    conn.execute("DELETE FROM memory_items WHERE id = %s", (memory_id,))
    job = conn.execute(
        "INSERT INTO deletion_jobs (workspace_id, resource_type, resource_id, requested_by, scope, status,"
        " completed_at, detail) VALUES (%s, 'memory', %s, %s, %s, 'completed', now(), %s) RETURNING id",
        (m["workspace_id"], memory_id, principal, ["memory_items", "memory_versions", "memory_sources"],
         Jsonb({"versions_deleted": versions, "source_links_deleted": sources})),
    ).fetchone()
    return str(job["id"])


@_tx
def expire_due(conn: psycopg.Connection, now: datetime | None = None) -> int:
    now = now or _now()
    rows = conn.execute(
        "UPDATE memory_items SET status = 'expired', updated_at = %s WHERE expires_at <= %s"
        " AND status IN ('proposed', 'active', 'needs_review') RETURNING id", (now, now)).fetchall()
    for r in rows:
        _version(conn, r["id"], "expired", None, "TTL reached")
    return len(rows)


def on_document_deleted(conn: psycopg.Connection, document_id: str) -> int:
    """Called inside the document deletion job (same transaction). Removes source links;
    a memory left with no source goes back to needs_review. Returns links removed."""
    affected = conn.execute("DELETE FROM memory_sources WHERE document_id = %s RETURNING memory_id",
                            (document_id,)).fetchall()
    for mid in {r["memory_id"] for r in affected}:
        left = conn.execute("SELECT count(*) AS n FROM memory_sources WHERE memory_id = %s",
                            (mid,)).fetchone()["n"]
        if left == 0:
            row = conn.execute("UPDATE memory_items SET status = 'needs_review', updated_at = now()"
                               " WHERE id = %s AND status IN ('active', 'proposed') RETURNING id",
                               (mid,)).fetchone()
            if row:
                _version(conn, mid, "source_deleted", None, f"source document {document_id} deleted")
    return len(affected)


# ------------------------------------------------------------------ read side

_RECALL_SQL = """
SELECT m.id, m.type, m.subject_key, m.statement, m.revision, m.confidence_label, m.expires_at,
       m.reviewed_by, m.reviewed_at,
       COALESCE(array_agg(s.document_id) FILTER (WHERE s.document_id IS NOT NULL), '{}') AS sources
FROM memory_items m
JOIN workspace_memberships wm ON wm.workspace_id = m.workspace_id AND wm.principal_id = %(principal)s
LEFT JOIN memory_sources s ON s.memory_id = m.id
WHERE m.workspace_id = %(workspace)s
  AND m.status = 'active'
  AND (m.expires_at IS NULL OR m.expires_at > %(now)s)
  AND (%(subject)s::text IS NULL OR m.subject_key = %(subject)s OR m.subject_key LIKE %(subject)s || '.%%')
GROUP BY m.id
ORDER BY m.subject_key, m.updated_at DESC
"""


def recall(conn: psycopg.Connection, principal: str, ws_id: str, subject: str | None = None,
           now: datetime | None = None) -> list[dict]:
    """Active, unexpired memories of one workspace. ACL is in the SQL; TTL is enforced at read
    time, so an expired memory is never served even if expire_due() has not run yet."""
    rows = conn.execute(_RECALL_SQL, {"principal": principal, "workspace": ws_id,
                                      "now": now or _now(), "subject": subject}).fetchall()
    conn.commit()
    return [{**r, "id": str(r["id"]), "sources": [str(s) for s in r["sources"]]} for r in rows]


def history(conn: psycopg.Connection, principal: str, memory_id: str) -> list[dict]:
    m = _load(conn, memory_id, lock=False)
    acl.require_role(conn, str(m["workspace_id"]), principal, acl.READ_ROLES)
    rows = conn.execute("SELECT seq, revision, statement, status, change_kind, editor, note, changed_at"
                        " FROM memory_versions WHERE memory_id = %s ORDER BY seq", (memory_id,)).fetchall()
    conn.commit()
    return rows


def pending(conn: psycopg.Connection, principal: str, ws_id: str) -> list[dict]:
    """The review queue: proposed + needs_review."""
    acl.require_role(conn, ws_id, principal, acl.READ_ROLES)
    rows = conn.execute("SELECT id, type, subject_key, statement, status, proposer_kind, review_note"
                        " FROM memory_items WHERE workspace_id = %s AND status IN ('proposed', 'needs_review')"
                        " ORDER BY created_at", (ws_id,)).fetchall()
    conn.commit()
    return rows
