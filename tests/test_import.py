"""Dedup + versioning (plan W2 exit: '같은 파일 3회 적재해도 중복 없음')."""
import shutil
from pathlib import Path

import pytest

from genesis import importer, search
from genesis.demo import FIXTURES_DIR, PERSONAL_WS


def _counts(conn):
    return conn.execute(
        "SELECT (SELECT count(*) FROM documents) AS docs,"
        " (SELECT count(*) FROM document_versions) AS versions,"
        " (SELECT count(*) FROM chunks) AS chunks,"
        " (SELECT count(*) FROM sources) AS sources"
    ).fetchone()


@pytest.fixture
def note(tmp_path) -> Path:
    p = tmp_path / "coffee-brewing-notes.md"
    shutil.copy(FIXTURES_DIR / "personal" / "coffee-brewing-notes.md", p)
    return p


def test_same_file_imported_three_times_creates_one_document(conn, world, note):
    alice, ws = world["alice"], world[PERSONAL_WS]
    actions = [importer.import_file(conn, alice, ws, note).action for _ in range(3)]
    assert actions == ["created", "unchanged", "unchanged"]
    c = _counts(conn)
    assert (c["docs"], c["versions"], c["sources"]) == (1, 1, 1)
    logs = conn.execute("SELECT action FROM import_logs ORDER BY id").fetchall()
    assert [r["action"] for r in logs] == actions
    assert len(search.search(conn, alice, ws, "pour-over").ranked_documents()) == 1


def test_crlf_or_bom_copy_is_still_a_duplicate(conn, world, note):
    alice, ws = world["alice"], world[PERSONAL_WS]
    importer.import_file(conn, alice, ws, note)
    note.write_bytes(b"\xef\xbb\xbf" + note.read_bytes().replace(b"\n", b"\r\n"))
    assert importer.import_file(conn, alice, ws, note).action == "unchanged"
    assert _counts(conn)["versions"] == 1


def test_full_fixture_corpus_reimport_is_idempotent(conn, corpus):
    before = _counts(conn)
    assert before["docs"] >= 20
    again = importer.import_tree(conn, corpus["alice"], corpus[PERSONAL_WS],
                                 FIXTURES_DIR / "personal", uri_prefix="fixture://personal/")
    assert {r.action for r in again} == {"unchanged"}
    assert _counts(conn) == before


def test_modified_file_creates_new_version_and_search_follows_it(conn, world, note):
    alice, ws = world["alice"], world[PERSONAL_WS]
    first = importer.import_file(conn, alice, ws, note)
    note.write_text(note.read_text(encoding="utf-8").replace("Ethiopia", "Kenya"), encoding="utf-8")
    second = importer.import_file(conn, alice, ws, note)

    assert second.action == "new_version" and second.version_no == 2
    assert second.document_id == first.document_id and second.version_id != first.version_id
    current = conn.execute("SELECT current_version_id FROM documents WHERE id = %s",
                           (first.document_id,)).fetchone()["current_version_id"]
    assert str(current) == second.version_id
    # history kept, but only the current version is searchable
    assert _counts(conn)["versions"] == 2
    assert search.search(conn, alice, ws, "Kenya").status == "ok"
    assert search.search(conn, alice, ws, "Ethiopia").status == "no_results"
    # re-importing the same modified file is a no-op again
    assert importer.import_file(conn, alice, ws, note).action == "unchanged"


def test_citation_offsets_point_into_stored_version(conn, world, note):
    alice, ws = world["alice"], world[PERSONAL_WS]
    importer.import_file(conn, alice, ws, note)
    hit = search.search(conn, alice, ws, "bloom seconds").hits[0]
    content = conn.execute("SELECT content FROM document_versions WHERE id = %s",
                           (hit.version_id,)).fetchone()["content"]
    assert content[hit.char_start:hit.char_end] == hit.text
    assert "Bloom" in hit.text


def test_file_with_secret_is_rejected_and_not_stored(conn, world, tmp_path):
    alice, ws = world["alice"], world[PERSONAL_WS]
    bad = tmp_path / "leak.md"
    bad.write_text("# notes\napi_key = abcdef1234567890\n", encoding="utf-8")
    res = importer.import_file(conn, alice, ws, bad)
    assert res.action == "rejected" and "credential_assignment" in res.detail
    assert _counts(conn)["docs"] == 0
    log = conn.execute("SELECT action, content_hash FROM import_logs").fetchone()
    assert log == {"action": "rejected", "content_hash": None}


def test_unsupported_file_type_rejected(conn, world, tmp_path):
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"%PDF-1.7")
    with pytest.raises(importer.ImportRejected):
        importer.import_file(conn, world["alice"], world[PERSONAL_WS], pdf)
