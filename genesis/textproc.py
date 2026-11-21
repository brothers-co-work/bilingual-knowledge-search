"""Pure text processing: normalization, hashing, frontmatter, chunking, lexical terms.

No database access here, so everything is unit-testable.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime

HANGUL_RUN = re.compile(r"[가-힣]+")
LATIN_TOKEN = re.compile(r"[a-z0-9]+")
BLOCK_RE = re.compile(r"(?:[^\n]|\n(?![ \t]*(?:\n|$)))+")  # runs of non-blank lines

DEFAULT_MAX_CHUNK_CHARS = 700

# Conservative secret / PII guards. A match rejects the whole file (nothing is stored).
SECRET_PATTERNS: dict[str, re.Pattern[str]] = {
    "openai_like_key": re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}"),
    "aws_access_key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "private_key_block": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "github_token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"),
    "slack_token": re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    "credential_assignment": re.compile(
        r"(?i)\b(password|passwd|api[_-]?key|secret[_-]?key|access[_-]?token)\s*[:=]\s*\S{6,}"
    ),
    "kr_resident_registration_no": re.compile(r"\b\d{6}-[1-4]\d{6}\b"),
}


# ---------------------------------------------------------------- normalization

def normalize(raw: str) -> str:
    """Canonical form used for hashing *and* citation offsets.

    NFC, strip BOM, CRLF/CR -> LF, strip trailing spaces per line, exactly one
    trailing newline. Two files that differ only in these respects are duplicates.
    """
    text = unicodedata.normalize("NFC", raw).lstrip("﻿")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    return text.strip("\n") + "\n"


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def find_secrets(text: str) -> list[str]:
    return [name for name, pat in SECRET_PATTERNS.items() if pat.search(text)]


# ---------------------------------------------------------------- frontmatter

def parse_frontmatter(content: str) -> tuple[dict, int]:
    """Parse a minimal `---` YAML-ish block. Returns (metadata, body_start_offset)."""
    if not content.startswith("---\n"):
        return {}, 0
    end = content.find("\n---\n", 4)
    if end == -1:
        return {}, 0
    meta: dict = {}
    for line in content[4:end].split("\n"):
        if ":" not in line or line.lstrip().startswith("#"):
            continue
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip().strip("'\"")
        if value.startswith("[") and value.endswith("]"):
            meta[key] = [v.strip().strip("'\"") for v in value[1:-1].split(",") if v.strip()]
        else:
            meta[key] = value
    return meta, end + len("\n---\n")


def parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.combine(date.fromisoformat(value[:10]), datetime.min.time())
    except ValueError:
        return None


def detect_language(text: str) -> str:
    hangul = sum(len(m) for m in HANGUL_RUN.findall(text))
    latin = sum(len(m) for m in LATIN_TOKEN.findall(text.lower()))
    if hangul == 0 and latin == 0:
        return "und"
    ratio = hangul / (hangul + latin)
    if ratio > 0.6:
        return "ko"
    if ratio < 0.15:
        return "en"
    return "mixed"


def extract_title(content: str, body_start: int, meta: dict, fallback: str) -> str:
    if meta.get("title"):
        return meta["title"]
    for line in content[body_start:].split("\n"):
        if line.startswith("# "):
            return line[2:].strip()
    return fallback


# ---------------------------------------------------------------- chunking

@dataclass(frozen=True)
class Chunk:
    ordinal: int
    char_start: int
    char_end: int
    text: str

    @property
    def token_count(self) -> int:  # rough: whitespace tokens
        return len(self.text.split())


def _split_long(content: str, start: int, end: int, max_chars: int) -> list[tuple[int, int]]:
    spans = []
    while end - start > max_chars:
        cut = content.rfind(" ", start + max_chars // 2, start + max_chars)
        if cut == -1:
            cut = start + max_chars
        spans.append((start, cut))
        start = cut
        while start < end and content[start] in " \n":
            start += 1
    if end > start:
        spans.append((start, end))
    return spans


def chunk_markdown(content: str, body_start: int = 0,
                   max_chars: int = DEFAULT_MAX_CHUNK_CHARS) -> list[Chunk]:
    """Heading-aware paragraph packing. Invariant: chunk.text == content[start:end]."""
    blocks: list[tuple[int, int]] = []
    for m in BLOCK_RE.finditer(content, body_start):
        if m.group().strip():
            blocks.extend(_split_long(content, m.start(), m.end(), max_chars))

    spans: list[tuple[int, int]] = []
    cur: list[int] | None = None
    cur_has_body = False  # a chunk made only of headings is merged into the next section
    for start, end in blocks:
        is_heading = content[start:end].lstrip().startswith("#")
        if cur is not None and ((is_heading and cur_has_body) or end - cur[0] > max_chars):
            spans.append((cur[0], cur[1]))
            cur = None
        if cur is None:
            cur, cur_has_body = [start, end], False
        else:
            cur[1] = end
        cur_has_body = cur_has_body or not is_heading
    if cur is not None:
        spans.append((cur[0], cur[1]))

    return [Chunk(i, s, e, content[s:e]) for i, (s, e) in enumerate(spans)]


# ---------------------------------------------------------------- lexical terms

def _hangul_bigrams(run: str) -> list[str]:
    if len(run) < 2:
        return [run]
    return [run[i:i + 2] for i in range(len(run) - 1)]


def document_terms(text: str) -> tuple[str, str]:
    """Return (latin_text, hangul_text) for to_tsvector('english' / 'simple').

    Korean has no built-in PostgreSQL parser, and particles (은/는/을/를…) glue
    onto nouns, so we index each Hangul run whole *plus* its character bigrams.
    """
    t = unicodedata.normalize("NFKC", text).lower()
    latin = " ".join(LATIN_TOKEN.findall(t))
    hangul: list[str] = []
    for run in HANGUL_RUN.findall(t):
        hangul.append(run)
        if len(run) > 2:
            hangul.extend(_hangul_bigrams(run))
    return latin, " ".join(hangul)


def query_terms(query: str) -> tuple[list[str], list[str]]:
    """Return (latin_tokens, hangul_terms). Hangul words are reduced to bigrams so
    '검색은' in a doc and '검색' / '검색을' in a query still meet."""
    t = unicodedata.normalize("NFKC", query).lower()
    latin = list(dict.fromkeys(LATIN_TOKEN.findall(t)))
    hangul: list[str] = []
    for run in HANGUL_RUN.findall(t):
        hangul.extend(_hangul_bigrams(run))
    return latin, list(dict.fromkeys(hangul))
