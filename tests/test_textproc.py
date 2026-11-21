from genesis import textproc


def test_normalize_makes_line_ending_bom_and_trailing_space_irrelevant():
    a = "# 제목\nline one  \nline two\n"
    b = "﻿# 제목\r\nline one\r\nline two\r\n\r\n"
    assert textproc.normalize(a) == textproc.normalize(b)
    assert textproc.sha256(textproc.normalize(a)) == textproc.sha256(textproc.normalize(b))


def test_normalize_unifies_nfd_and_nfc_hangul():
    import unicodedata
    nfc = "한국어 문서\n"
    nfd = unicodedata.normalize("NFD", nfc)
    assert nfc != nfd
    assert textproc.normalize(nfd) == textproc.normalize(nfc)


def test_frontmatter_and_title():
    content = textproc.normalize("---\ntitle: 테스트 문서\ndate: 2026-11-01\ntags: [a, b]\n---\n# Heading\nbody\n")
    meta, body_start = textproc.parse_frontmatter(content)
    assert meta == {"title": "테스트 문서", "date": "2026-11-01", "tags": ["a", "b"]}
    assert content[body_start:].startswith("# Heading")
    assert textproc.extract_title(content, body_start, {}, "fallback") == "Heading"


def test_chunks_are_exact_slices_and_split_on_headings():
    body = "# A\n\npara one\n\n## B\n\n" + ("가나다 " * 300) + "\n\n## C\n\nend\n"
    content = textproc.normalize(body)
    chunks = textproc.chunk_markdown(content, max_chars=200)
    assert len(chunks) >= 4
    for ch in chunks:
        assert content[ch.char_start:ch.char_end] == ch.text  # citation offsets reproduce
        assert len(ch.text) <= 200 or "\n" in ch.text
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))
    starts = [c.text.lstrip()[:4] for c in chunks]
    assert "## B" in starts and "## C" in starts


def test_hangul_terms_survive_particles():
    _, doc_hangul = textproc.document_terms("검색은 정확해야 한다")
    _, q_hangul = textproc.query_terms("검색을")
    assert "검색" in doc_hangul.split()
    assert "검색" in q_hangul


def test_secret_detection():
    assert textproc.find_secrets("key sk-abcdefghijklmnopqrstuvwxyz123456") == ["openai_like_key"]
    assert "kr_resident_registration_no" in textproc.find_secrets("주민번호 900101-1234567")
    assert textproc.find_secrets("Credentials are kept in the password manager.") == []
