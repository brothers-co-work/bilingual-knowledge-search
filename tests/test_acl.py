"""Personal ↔ Business isolation (plan §1 '권한 경계: 무단 검색 성공 0건')."""
import psycopg
import pytest
from psycopg import sql

from genesis import acl, deletion, importer, search
from genesis.demo import BUSINESS_WS, PERSONAL_WS
from genesis.search import _SEARCH_SQL, _tsquery


def test_personal_terms_never_surface_in_business_search(conn, corpus):
    alice = corpus["alice"]
    personal = search.search(conn, alice, corpus[PERSONAL_WS], "김치찌개 레시피")
    assert personal.ranked_documents()[0] == "fixture://personal/김치찌개-레시피.md"
    business = search.search(conn, alice, corpus[BUSINESS_WS], "김치찌개 레시피")
    assert all(h.canonical_uri.startswith("fixture://business/") for h in business.hits)


def test_shared_term_returns_only_own_workspace(conn, corpus):
    """'coffee' exists in both spaces; each search sees only its own workspace."""
    alice = corpus["alice"]
    p = search.search(conn, alice, corpus[PERSONAL_WS], "coffee")
    b = search.search(conn, alice, corpus[BUSINESS_WS], "coffee")
    assert p.ranked_documents() == ["fixture://personal/coffee-brewing-notes.md"]
    assert b.ranked_documents() == ["fixture://business/vendor-email-prompt-injection-sample.md"]


@pytest.mark.parametrize("who", ["bob", "carol"])
def test_non_member_is_forbidden_and_gets_no_rows(conn, corpus, who):
    res = search.search(conn, corpus[who], corpus[PERSONAL_WS], "coffee")
    assert res.status == "forbidden" and res.hits == []


def test_sql_itself_enforces_membership_without_python_precheck(conn, corpus):
    """Even if the Python role check were bypassed, the SQL returns nothing."""
    tsq = _tsquery(["coffee"], [])
    for who in ("carol", "bob"):
        rows = conn.execute(sql.SQL(_SEARCH_SQL).format(tsquery=tsq),
                            {"principal": corpus[who], "workspace": corpus[PERSONAL_WS], "k": 10}).fetchall()
        assert rows == []
    conn.rollback()


def test_revoked_membership_loses_access_immediately(conn, corpus):
    assert search.search(conn, corpus["bob"], corpus[BUSINESS_WS], "pricing").status == "ok"
    acl.revoke(conn, corpus[BUSINESS_WS], corpus["bob"])
    conn.commit()
    assert search.search(conn, corpus["bob"], corpus[BUSINESS_WS], "pricing").status == "forbidden"


def test_viewer_cannot_import_or_delete(conn, corpus):
    with pytest.raises(acl.AccessDenied):
        importer.import_text(conn, corpus["bob"], corpus[BUSINESS_WS], "fixture://business/x.md", "# x\n")
    doc = search.search(conn, corpus["alice"], corpus[BUSINESS_WS], "pricing").hits[0].document_id
    with pytest.raises(acl.AccessDenied):
        deletion.request_document_deletion(conn, corpus["bob"], doc)


def test_cannot_import_into_or_delete_from_foreign_workspace(conn, corpus):
    with pytest.raises(acl.AccessDenied):
        importer.import_text(conn, corpus["carol"], corpus[PERSONAL_WS], "fixture://personal/x.md", "# x\n")
    doc = search.search(conn, corpus["alice"], corpus[PERSONAL_WS], "coffee").hits[0].document_id
    with pytest.raises(acl.AccessDenied):
        deletion.request_document_deletion(conn, corpus["bob"], doc)


def test_document_cannot_reference_source_in_other_workspace(conn, corpus):
    """Schema-level guard: composite FK (source_id, workspace_id)."""
    src = conn.execute("INSERT INTO sources (workspace_id, source_type, canonical_uri)"
                       " VALUES (%s, 'markdown_file', 'fixture://personal/unused.md') RETURNING id",
                       (corpus[PERSONAL_WS],)).fetchone()["id"]
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute("INSERT INTO documents (workspace_id, source_id, title) VALUES (%s, %s, 'x')",
                     (corpus[BUSINESS_WS], src))
    conn.rollback()
