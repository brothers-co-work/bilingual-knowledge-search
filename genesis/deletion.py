"""Two-phase document deletion.

1. request_document_deletion: soft delete (deleted_at) + a `deletion_jobs` row, in
   one transaction. The document disappears from search immediately because the
   retriever requires deleted_at IS NULL.
2. process_deletion_jobs: purges derived data (embeddings, retrieval snapshot rows,
   chunks + FTS entries, all stored versions/content) and leaves a tombstone row
   with no title. Recorded counts go
   into deletion_jobs.detail so the deletion is auditable.

The user's original file on disk is never touched: GENESIS does not own it.
"""
from __future__ import annotations

import psycopg
from psycopg.types.json import Jsonb

from . import acl, memory

DOCUMENT_SCOPE = ["search_index", "chunks", "document_versions", "stored_content",
                  "chunk_embeddings", "retrieval_snapshots", "answer_citations",
                  "memory_source_links", "caches(none)"]


def request_document_deletion(conn: psycopg.Connection, principal: str, document_id: str) -> str:
    try:
        doc = conn.execute(
            "SELECT id, workspace_id, deleted_at FROM documents WHERE id = %s FOR UPDATE",
            (document_id,),
        ).fetchone()
        if not doc:
            raise acl.NotFound(f"document {document_id}")
        acl.require_role(conn, str(doc["workspace_id"]), principal, acl.WRITE_ROLES)
        existing = conn.execute(
            "SELECT id FROM deletion_jobs WHERE resource_type = 'document' AND resource_id = %s",
            (document_id,),
        ).fetchone()
        if existing:
            conn.commit()
            return str(existing["id"])
        conn.execute("UPDATE documents SET deleted_at = now() WHERE id = %s", (document_id,))
        # memories citing this document lose the link now and go back to review
        memory.on_document_deleted(conn, document_id)
        job = conn.execute(
            "INSERT INTO deletion_jobs (workspace_id, resource_type, resource_id, requested_by, scope)"
            " VALUES (%s, 'document', %s, %s, %s) RETURNING id",
            (doc["workspace_id"], document_id, principal, DOCUMENT_SCOPE),
        ).fetchone()
        conn.commit()
        return str(job["id"])
    except Exception:
        conn.rollback()
        raise


def process_deletion_jobs(conn: psycopg.Connection, limit: int = 100) -> list[dict]:
    """Run pending jobs. Each job is its own transaction; failures are recorded."""
    jobs = conn.execute(
        "SELECT id, resource_id FROM deletion_jobs WHERE status = 'pending'"
        " ORDER BY requested_at LIMIT %s",
        (limit,),
    ).fetchall()
    conn.commit()
    done = []
    for job in jobs:
        try:
            doc_id = job["resource_id"]
            embeddings = conn.execute(
                "DELETE FROM chunk_embeddings WHERE chunk_id IN"
                " (SELECT id FROM chunks WHERE document_id = %s)", (doc_id,)).rowcount
            snapshots = conn.execute(
                "DELETE FROM retrieval_snapshots WHERE document_id = %s", (doc_id,)).rowcount
            citations = conn.execute(
                "DELETE FROM answer_citations WHERE document_id = %s", (doc_id,)).rowcount
            memory_links = memory.on_document_deleted(conn, doc_id)
            chunks = conn.execute("DELETE FROM chunks WHERE document_id = %s", (doc_id,)).rowcount
            conn.execute(
                "UPDATE documents SET current_version_id = NULL, title = NULL, language = NULL,"
                " updated_at = now() WHERE id = %s",
                (doc_id,),
            )
            versions = conn.execute(
                "DELETE FROM document_versions WHERE document_id = %s", (doc_id,)
            ).rowcount
            detail = {"chunks_deleted": chunks, "versions_deleted": versions,
                      "embeddings_deleted": embeddings, "snapshot_rows_deleted": snapshots,
                      "answer_citations_deleted": citations,
                      "memory_source_links_deleted": memory_links,
                      "original_file": "not_touched (owned by user)"}
            conn.execute(
                "UPDATE deletion_jobs SET status = 'completed', completed_at = now(), detail = %s"
                " WHERE id = %s",
                (Jsonb(detail), job["id"]),
            )
            conn.commit()
            done.append({"job_id": str(job["id"]), **detail})
        except Exception as exc:  # record and continue with the next job
            conn.rollback()
            conn.execute(
                "UPDATE deletion_jobs SET status = 'failed', detail = %s WHERE id = %s",
                (Jsonb({"error": str(exc)}), job["id"]),
            )
            conn.commit()
    return done
