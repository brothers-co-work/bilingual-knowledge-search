"""Deterministic demo/test world built only from the repo's own fixtures."""
from __future__ import annotations

from pathlib import Path

import psycopg

from . import acl, embeddings, importer

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"

PERSONAL_WS = "alice-personal"
BUSINESS_WS = "saebyeok-business"


def seed(conn: psycopg.Connection, import_fixtures: bool = True, embedder=None) -> dict:
    """alice owns both workspaces; bob is a business viewer; carol has no membership.

    With `embedder`, every imported chunk is also embedded."""
    ids = {h: acl.ensure_principal(conn, h) for h in ("alice", "bob", "carol")}
    ids[PERSONAL_WS] = acl.create_workspace(conn, PERSONAL_WS, "Alice — Personal Knowledge",
                                            "personal", "alice")
    ids[BUSINESS_WS] = acl.create_workspace(conn, BUSINESS_WS, "Saebyeok Tea — Business Knowledge",
                                            "business", "alice")
    acl.grant(conn, ids[BUSINESS_WS], ids["bob"], "viewer")
    conn.commit()
    if import_fixtures:
        for ws_slug, sub in ((PERSONAL_WS, "personal"), (BUSINESS_WS, "business")):
            importer.import_tree(conn, ids["alice"], ids[ws_slug], FIXTURES_DIR / sub,
                                 uri_prefix=f"fixture://{sub}/")
        if embedder is not None:
            embeddings.embed_pending(conn, embedder)
    return ids
