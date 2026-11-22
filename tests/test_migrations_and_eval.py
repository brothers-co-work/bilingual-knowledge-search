from psycopg import sql

from genesis import db, demo, evaluate

SCRATCH = "genesis_test_migrations"


def test_migration_down_then_up_round_trips():
    conn = db.connect(SCRATCH)
    try:
        assert db.migrate(conn) == ["0001_init", "0002_chunk_embeddings", "0003_answers", "0004_memory"]
        assert db.migrate(conn) == []  # idempotent
        assert db.migrate(conn, "down") == ["0004_memory", "0003_answers", "0002_chunk_embeddings", "0001_init"]
        tables = conn.execute("SELECT count(*) AS n FROM information_schema.tables"
                              " WHERE table_schema = %s AND table_name <> 'schema_migrations'",
                              (SCRATCH,)).fetchone()["n"]
        assert tables == 0
        assert db.migrate(conn) == ["0001_init", "0002_chunk_embeddings", "0003_answers", "0004_memory"]
    finally:
        conn.rollback()
        conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(SCRATCH)))
        conn.commit()
        conn.close()


def test_eval_runs_over_50_queries_with_zero_leaks(conn, corpus):
    report = evaluate.run(conn)
    assert report["overall"]["n"] == 50
    assert report["cross_workspace_leaks"] == 0
    assert report["by_category"]["abstain"]["abstain_accuracy"] == 1.0
    # regression floor for the lexical baseline on same-language questions
    assert report["by_category"]["single_fact"]["recall_at_5"] >= 0.9
    stored = conn.execute("SELECT count(*) AS n FROM evaluations WHERE run_id = %s",
                          (report["run_id"],)).fetchone()["n"]
    assert stored == 50


def test_retrieval_log_stores_hash_not_query_text(conn, corpus):
    from genesis import search
    search.search(conn, corpus["alice"], corpus[demo.PERSONAL_WS], "secret plan about coffee")
    row = conn.execute("SELECT * FROM retrieval_runs ORDER BY id DESC LIMIT 1").fetchone()
    assert "coffee" not in str(row.values())
    assert len(row["query_hash"]) == 64
