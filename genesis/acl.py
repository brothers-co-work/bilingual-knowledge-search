"""Principals, workspaces, memberships and the role checks every operation uses."""
from __future__ import annotations

import psycopg

READ_ROLES = ("owner", "editor", "viewer")
WRITE_ROLES = ("owner", "editor")


class AccessDenied(Exception):
    """The principal has no (sufficient) membership in the workspace."""


class NotFound(Exception):
    pass


def ensure_principal(conn: psycopg.Connection, handle: str, display_name: str | None = None) -> str:
    row = conn.execute(
        "INSERT INTO principals (handle, display_name) VALUES (%s, %s) "
        "ON CONFLICT (handle) DO UPDATE SET handle = EXCLUDED.handle RETURNING id",
        (handle, display_name or handle),
    ).fetchone()
    return str(row["id"])


def principal_id(conn: psycopg.Connection, handle: str) -> str:
    row = conn.execute("SELECT id FROM principals WHERE handle = %s", (handle,)).fetchone()
    if not row:
        raise NotFound(f"principal {handle!r}")
    return str(row["id"])


def create_workspace(conn: psycopg.Connection, slug: str, name: str,
                     classification: str, owner_handle: str) -> str:
    owner = principal_id(conn, owner_handle)
    row = conn.execute(
        "INSERT INTO workspaces (slug, name, classification, owner_id) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (slug) DO UPDATE SET name = EXCLUDED.name RETURNING id",
        (slug, name, classification, owner),
    ).fetchone()
    ws = str(row["id"])
    grant(conn, ws, owner, "owner")
    return ws


def workspace_id(conn: psycopg.Connection, slug: str) -> str:
    row = conn.execute("SELECT id FROM workspaces WHERE slug = %s", (slug,)).fetchone()
    if not row:
        raise NotFound(f"workspace {slug!r}")
    return str(row["id"])


def grant(conn: psycopg.Connection, ws_id: str, principal: str, role: str) -> None:
    conn.execute(
        "INSERT INTO workspace_memberships (workspace_id, principal_id, role) VALUES (%s, %s, %s) "
        "ON CONFLICT (workspace_id, principal_id) DO UPDATE SET role = EXCLUDED.role",
        (ws_id, principal, role),
    )


def revoke(conn: psycopg.Connection, ws_id: str, principal: str) -> None:
    conn.execute(
        "DELETE FROM workspace_memberships WHERE workspace_id = %s AND principal_id = %s",
        (ws_id, principal),
    )


def role_of(conn: psycopg.Connection, ws_id: str, principal: str) -> str | None:
    row = conn.execute(
        "SELECT role FROM workspace_memberships WHERE workspace_id = %s AND principal_id = %s",
        (ws_id, principal),
    ).fetchone()
    return row["role"] if row else None


def require_role(conn: psycopg.Connection, ws_id: str, principal: str,
                 allowed: tuple[str, ...]) -> str:
    role = role_of(conn, ws_id, principal)
    if role not in allowed:
        raise AccessDenied(f"principal {principal} lacks {allowed} on workspace {ws_id}")
    return role
