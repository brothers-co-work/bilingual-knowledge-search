"""Tests run in an isolated schema (`genesis_test`) inside the genesis_engine DB.

The schema is dropped and rebuilt at session start, every table is truncated
before each test, and the schema is dropped again at the end. Nothing outside
this schema is touched.
"""
from __future__ import annotations

import os

import pytest
from psycopg import sql

from genesis import db, demo
from genesis.embeddings import HashEmbedder

TEST_SCHEMA = os.environ.get("GENESIS_TEST_SCHEMA", "genesis_test")
TABLES = ["memory_sources", "memory_versions", "memory_items", "answer_citations", "answer_runs", "evaluations", "retrieval_snapshots", "chunk_embeddings", "retrieval_runs", "deletion_jobs", "import_logs", "chunks",
          "document_versions", "documents", "sources", "workspace_memberships",
          "workspaces", "principals"]


def _drop(conn):
    conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(TEST_SCHEMA)))
    conn.commit()


@pytest.fixture(scope="session")
def _schema():
    conn = db.connect(TEST_SCHEMA)
    _drop(conn)
    conn.close()
    conn = db.connect(TEST_SCHEMA)
    db.migrate(conn)
    yield conn
    _drop(conn)
    conn.close()


@pytest.fixture
def conn(_schema):
    _schema.rollback()
    _schema.execute(sql.SQL("TRUNCATE {} RESTART IDENTITY CASCADE").format(
        sql.SQL(", ").join(sql.Identifier(t) for t in TABLES)))
    _schema.commit()
    return _schema


@pytest.fixture
def world(conn):
    """alice owns personal+business, bob is business viewer, carol has nothing. No docs yet."""
    return demo.seed(conn, import_fixtures=False)


@pytest.fixture
def corpus(conn):
    """Same world with all 25 fixtures imported (lexical only)."""
    return demo.seed(conn, import_fixtures=True)


@pytest.fixture
def hash_embedder():
    return HashEmbedder()


@pytest.fixture
def vcorpus(conn, hash_embedder):
    """All fixtures imported and embedded with the deterministic test embedder."""
    return demo.seed(conn, import_fixtures=True, embedder=hash_embedder)
