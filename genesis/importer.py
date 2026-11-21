"""Hash-deduplicating, versioning Markdown/text importer.

Only files the caller passes explicitly are read. Each file is one transaction:
  new source            -> 'created'      (document + version 1 + chunks)
  same normalized hash  -> 'unchanged'    (nothing written except the log row)
  different hash        -> 'new_version'  (version n+1, current_version_id moves)
  secret/PII detected   -> 'rejected'     (content is never stored)
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from . import acl, textproc

ALLOWED_SUFFIXES = {".md": "markdown_file", ".markdown": "markdown_file", ".txt": "text_file"}
MAX_FILE_BYTES = 2 * 1024 * 1024


@dataclass
class ImportResult:
    action: str
    canonical_uri: str
    document_id: str | None = None
    version_id: str | None = None
    version_no: int | None = None
    chunk_count: int = 0
    detail: str | None = None


class ImportRejected(Exception):
    pass


def _log(conn, ws_id, principal, uri, content_hash, result: ImportResult) -> None:
    conn.execute(
        "INSERT INTO import_logs (workspace_id, principal_id, canonical_uri, content_hash, action,"
        " document_id, version_id, detail) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (ws_id, principal, uri, content_hash, result.action, result.document_id,
         result.version_id, result.detail),
    )


def _insert_version(conn, doc_id: str, ws_id: str, version_no: int, content: str,
                    content_hash: str, meta: dict, body_start: int, title: str) -> tuple[str, int]:
    effective_at = textproc.parse_date(meta.get("date"))
    row = conn.execute(
        "INSERT INTO document_versions (document_id, workspace_id, version_no, content_hash,"
        " content, effective_at, metadata_json) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (doc_id, ws_id, version_no, content_hash, content, effective_at, Jsonb(meta)),
    ).fetchone()
    version_id = str(row["id"])
    title_latin, title_hangul = textproc.document_terms(title)
    chunks = textproc.chunk_markdown(content, body_start)
    with conn.cursor() as cur:
        for ch in chunks:
            latin, hangul = textproc.document_terms(ch.text)
            cur.execute(
                "INSERT INTO chunks (version_id, document_id, workspace_id, ordinal, text,"
                " char_start, char_end, token_count, content_hash, fts) VALUES"
                " (%(v)s, %(d)s, %(w)s, %(o)s, %(t)s, %(s)s, %(e)s, %(n)s, %(h)s,"
                "  setweight(to_tsvector('english', %(tl)s), 'A') ||"
                "  setweight(to_tsvector('simple', %(th)s), 'A') ||"
                "  setweight(to_tsvector('english', %(bl)s), 'B') ||"
                "  setweight(to_tsvector('simple', %(bh)s), 'B'))",
                {"v": version_id, "d": doc_id, "w": ws_id, "o": ch.ordinal, "t": ch.text,
                 "s": ch.char_start, "e": ch.char_end, "n": ch.token_count,
                 "h": textproc.sha256(ch.text), "tl": title_latin, "th": title_hangul,
                 "bl": latin, "bh": hangul},
            )
    return version_id, len(chunks)


def import_text(conn: psycopg.Connection, principal: str, ws_id: str, canonical_uri: str,
                raw: str, source_type: str = "markdown_file") -> ImportResult:
    """Import already-read text. Commits on success; rolls back on error."""
    try:
        acl.require_role(conn, ws_id, principal, acl.WRITE_ROLES)
        content = textproc.normalize(raw)
        content_hash = textproc.sha256(content)

        secrets = textproc.find_secrets(content)
        if secrets:
            result = ImportResult("rejected", canonical_uri,
                                  detail="possible secret/PII: " + ",".join(secrets))
            _log(conn, ws_id, principal, canonical_uri, None, result)
            conn.commit()
            return result

        meta, body_start = textproc.parse_frontmatter(content)
        title = textproc.extract_title(content, body_start, meta, Path(canonical_uri).stem)
        language = meta.get("language") or textproc.detect_language(content[body_start:])

        src = conn.execute(
            "INSERT INTO sources (workspace_id, source_type, canonical_uri) VALUES (%s, %s, %s)"
            " ON CONFLICT (workspace_id, canonical_uri) DO UPDATE SET source_type = EXCLUDED.source_type"
            " RETURNING id, consent_state",
            (ws_id, source_type, canonical_uri),
        ).fetchone()
        if src["consent_state"] != "granted":
            raise ImportRejected(f"consent revoked for {canonical_uri}")
        source_id = str(src["id"])

        doc = conn.execute(
            "SELECT d.id, v.content_hash, v.version_no FROM documents d"
            " JOIN document_versions v ON v.id = d.current_version_id"
            " WHERE d.source_id = %s AND d.deleted_at IS NULL FOR UPDATE OF d",
            (source_id,),
        ).fetchone()

        if doc and doc["content_hash"] == content_hash:
            result = ImportResult("unchanged", canonical_uri, str(doc["id"]),
                                  version_no=doc["version_no"])
        elif doc:
            doc_id = str(doc["id"])
            version_no = doc["version_no"] + 1
            version_id, n = _insert_version(conn, doc_id, ws_id, version_no, content,
                                            content_hash, meta, body_start, title)
            conn.execute(
                "UPDATE documents SET current_version_id = %s, title = %s, language = %s,"
                " updated_at = now() WHERE id = %s",
                (version_id, title, language, doc_id),
            )
            result = ImportResult("new_version", canonical_uri, doc_id, version_id, version_no, n)
        else:
            row = conn.execute(
                "INSERT INTO documents (workspace_id, source_id, title, language)"
                " VALUES (%s, %s, %s, %s) RETURNING id",
                (ws_id, source_id, title, language),
            ).fetchone()
            doc_id = str(row["id"])
            version_id, n = _insert_version(conn, doc_id, ws_id, 1, content, content_hash,
                                            meta, body_start, title)
            conn.execute("UPDATE documents SET current_version_id = %s WHERE id = %s",
                         (version_id, doc_id))
            result = ImportResult("created", canonical_uri, doc_id, version_id, 1, n)

        _log(conn, ws_id, principal, canonical_uri, content_hash, result)
        conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise


def import_file(conn: psycopg.Connection, principal: str, ws_id: str, path: Path,
                canonical_uri: str | None = None) -> ImportResult:
    path = Path(path)
    source_type = ALLOWED_SUFFIXES.get(path.suffix.lower())
    if source_type is None:
        raise ImportRejected(f"unsupported file type: {path.name}")
    if path.is_symlink() or not path.is_file():
        raise ImportRejected(f"not a regular file: {path}")
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ImportRejected(f"file too large: {path}")
    raw = path.read_text(encoding="utf-8")
    uri = canonical_uri or path.resolve().as_uri()
    return import_text(conn, principal, ws_id, uri, raw, source_type)


def import_tree(conn: psycopg.Connection, principal: str, ws_id: str, root: Path,
                uri_prefix: str | None = None) -> list[ImportResult]:
    """Import every allowed file under an explicitly chosen directory (sorted, deterministic).

    With `uri_prefix`, canonical URIs are `<prefix><relative path>` so that results
    are reproducible regardless of where the repo is checked out.
    """
    root = Path(root)
    results = []
    for path in sorted(p for p in root.rglob("*") if p.suffix.lower() in ALLOWED_SUFFIXES):
        # NFC: macOS file systems may hand back decomposed (NFD) Hangul file names.
        uri = (unicodedata.normalize("NFC", f"{uri_prefix}{path.relative_to(root).as_posix()}")
               if uri_prefix else None)
        results.append(import_file(conn, principal, ws_id, path, uri))
    return results
