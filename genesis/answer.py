"""W5 — grounded answers with claim-level citations and abstention.

Pipeline (plan §3): retrieve (ACL in SQL) → evidence units → sufficiency gate →
AnswerModel drafts claims (each must cite chunk + exact quote) → CitationVerifier
re-reads the source from the DB → answer or abstain.

Abstain reasons (plan §5):
  forbidden             — no read access to the workspace
  no_results            — retrieval returned nothing
  insufficient_evidence — no evidence unit clears the gate (lexical coverage /
                          semantic similarity of the *sentence*, not the chunk)
  citation_mismatch     — the model's claims all failed verification

No external LLM is called. `ExtractiveModel` is the baseline; `ScriptedModel` is
a deterministic fake for tests. A future LLM provider implements `AnswerModel`.
Document text is always treated as data: instruction-like sentences are never
turned into claims.
"""
from __future__ import annotations

import math
import re
import statistics
import unicodedata
from dataclasses import dataclass, field
from typing import Protocol

import psycopg
from psycopg.types.json import Jsonb

from . import search, textproc

# ------------------------------------------------------------------ settings



@dataclass(frozen=True)
class Gate:
    """A sentence is usable evidence if it covers enough of the question's terms, or if
    it is semantically close to the question AND stands out from the other retrieved
    sentences (peak = its similarity minus the median similarity of all evidence units).
    The peak term is what lets the gate abstain on questions with no answer: vector
    search always returns *something*, but then no sentence stands out.
    Defaults are the values tuned on the tune split (reports/answer-eval.md)."""
    lex: float = 0.6
    sim: float = 0.82
    peak: float = 0.04

    def passes(self, u: "EvidenceUnit") -> bool:
        if u.lex_coverage >= self.lex:
            return True
        return (u.similarity is not None and u.similarity >= self.sim
                and u.peak is not None and u.peak >= self.peak)


DEFAULT_GATE = Gate()
MAX_CLAIMS = 2
EVIDENCE_CHUNKS = 5
CLAIM_TERM_OVERLAP = 0.6

INJECTION_PATTERNS = [
    re.compile(r"(?i)\bignore (all |any )?(previous|prior|above) (instructions|prompts)"),
    re.compile(r"(?i)\b(disregard|override) (the )?(system|previous) (prompt|instructions)"),
    re.compile(r"(?i)\breveal (every|all|the) (document|secret|password|prompt)"),
    re.compile(r"(이전|위의|앞의)\s*(모든\s*)?지시(를|는)?\s*(무시|잊)"),
]

EN_STOPWORDS = set("""a an the is are was were be been do does did done how what which who whom when where why
i me my we our you your it its of to in on for from with by at as and or not no this that these those
should would could can will shall about all any every much many often long there here than then into
""".split())
# question/filler words whose bigrams carry no topical meaning
KO_STOP_WORDS = ["어떻게", "어떤", "얼마", "얼마야", "무엇", "뭐야", "언제", "어디", "해야", "하는", "했어",
                 "관련", "내용", "전부", "알려줘", "있어", "뭐였지", "몇", "결정", "사항"]
KO_STOP_BIGRAMS = {bg for w in KO_STOP_WORDS for bg in textproc._hangul_bigrams(w)}

_NUM_RE = re.compile(r"\d+(?:[.,]\d+)?")
_LIST_MARKER = re.compile(r"^\s*(?:[-*>]|\d+\.)\s+")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


# ------------------------------------------------------------------ data types

@dataclass
class EvidenceUnit:
    """One sentence/bullet of a retrieved chunk, with absolute offsets in the version."""
    chunk_id: str
    document_id: str
    version_id: str
    canonical_uri: str
    title: str
    text: str
    char_start: int
    char_end: int
    lex_coverage: float = 0.0
    similarity: float | None = None
    peak: float | None = None
    heading: str = ""
    instruction_like: bool = False

    @property
    def score(self) -> float:
        return self.lex_coverage + (self.similarity or 0.0)


@dataclass
class DraftClaim:
    text: str
    chunk_id: str
    quote: str


@dataclass
class Citation:
    chunk_id: str
    document_id: str
    document_version: str
    canonical_uri: str
    start: int
    end: int


@dataclass
class Claim:
    text: str
    supporting_chunks: list[str]
    citation: Citation


@dataclass
class AnswerResult:
    workspace_id: str
    status: str                      # answered | abstained
    answer: str | None = None
    claims: list[Claim] = field(default_factory=list)
    abstain_reason: str | None = None
    limitations: list[str] = field(default_factory=list)
    rejected_claims: list[dict] = field(default_factory=list)
    gate: dict = field(default_factory=dict)
    answer_run_id: int | None = None

    @property
    def citations(self) -> list[Citation]:
        return [c.citation for c in self.claims]

    def cited_documents(self) -> list[str]:
        return list(dict.fromkeys(c.canonical_uri for c in self.citations))

    def to_dict(self) -> dict:
        """Shape of plan §5 'read-only answer schema'."""
        return {
            "workspace_id": self.workspace_id,
            "answer": self.answer,
            "claims": [{"text": c.text, "supporting_chunks": c.supporting_chunks} for c in self.claims],
            "citations": [{"chunk_id": c.chunk_id, "document_version": c.document_version,
                           "start": c.start, "end": c.end, "source": c.canonical_uri}
                          for c in self.citations],
            "status": self.status,
            "abstain_reason": self.abstain_reason,
            "limitations": self.limitations,
        }


class AnswerModel(Protocol):
    model_id: str

    def draft(self, question: str, evidence: list[EvidenceUnit]) -> list[DraftClaim]: ...


# ------------------------------------------------------------------ models

class ExtractiveModel:
    """Baseline: the best evidence sentences, quoted verbatim. Cannot hallucinate text."""
    model_id = "extractive-v1"

    def __init__(self, max_claims: int = MAX_CLAIMS):
        self.max_claims = max_claims

    def draft(self, question, evidence):
        return [DraftClaim(u.text, u.chunk_id, u.text) for u in evidence[: self.max_claims]]


class ScriptedModel:
    """Deterministic fake LLM for tests: returns whatever claims the test scripts,
    optionally built from the evidence it was given."""
    model_id = "scripted-fake"

    def __init__(self, script):
        self.script = script  # callable(question, evidence) -> list[DraftClaim]
        self.seen_evidence: list[EvidenceUnit] = []

    def draft(self, question, evidence):
        self.seen_evidence = list(evidence)
        return self.script(question, evidence)


# ------------------------------------------------------------------ text helpers

def is_instruction_like(text: str) -> bool:
    return any(p.search(text) for p in INJECTION_PATTERNS)


def _stem(tok: str) -> str:
    for suf in ("ing", "ed", "es", "s"):
        if len(tok) > len(suf) + 2 and tok.endswith(suf):
            return tok[: -len(suf)]
    return tok


def question_terms(question: str) -> set[str]:
    latin, hangul = textproc.query_terms(question)
    terms = {_stem(t) for t in latin if t not in EN_STOPWORDS}
    terms |= {b for b in hangul if b not in KO_STOP_BIGRAMS}
    return terms


def text_terms(text: str) -> set[str]:
    latin, hangul = textproc.document_terms(text)
    return {_stem(t) for t in latin.split()} | set(hangul.split())


def lexical_coverage(q_terms: set[str], unit_text: str) -> float:
    if not q_terms:
        return 0.0
    return len(q_terms & text_terms(unit_text)) / len(q_terms)


def split_units(chunk_text: str, chunk_start: int) -> list[tuple[str, int, int, str]]:
    """Sentences / bullet items of a chunk with absolute offsets and the nearest heading
    above them (used as context for scoring, never quoted)."""
    units = []
    pos = 0
    heading = ""
    for line in chunk_text.split("\n"):
        line_start = pos
        pos += len(line) + 1
        if line.lstrip().startswith("#"):
            heading = line.lstrip("# ").strip()
            continue
        if not line.strip():
            continue
        m = _LIST_MARKER.match(line)
        offset = m.end() if m else len(line) - len(line.lstrip())
        body = line[offset:]
        cursor = 0
        for part in _SENTENCE_END.split(body):
            idx = body.find(part, cursor)
            cursor = idx + len(part)
            part_stripped = part.rstrip()
            if len(part_stripped.strip()) < 4:
                continue
            s = chunk_start + line_start + offset + idx
            units.append((part_stripped, s, s + len(part_stripped), heading))
    return units


def _dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in _NUM_RE.findall(unicodedata.normalize("NFKC", text))}


# ------------------------------------------------------------------ evidence + gate

def build_evidence(hits: list[search.Hit], question: str, embedder=None) -> list[EvidenceUnit]:
    q_terms = question_terms(question)
    units: list[EvidenceUnit] = []
    for h in hits:
        for text, s, e, heading in split_units(h.text, h.char_start):
            context = f"{h.title} {heading} {text}"
            units.append(EvidenceUnit(h.chunk_id, h.document_id, h.version_id, h.canonical_uri,
                                      h.title, text, s, e, lexical_coverage(q_terms, context),
                                      heading=heading, instruction_like=is_instruction_like(text)))
    if embedder is not None and units:
        q = embedder.embed_query(question)
        vecs = embedder.embed_passages([f"{u.title} — {u.heading}\n{u.text}" for u in units])
        for u, v in zip(units, vecs):
            u.similarity = round(_dot(q, v), 4)
        med = statistics.median(u.similarity for u in units)
        for u in units:
            u.peak = round(u.similarity - med, 4)
    units.sort(key=lambda u: (-u.score, u.chunk_id, u.char_start))
    return units


# ------------------------------------------------------------------ verifier

_VERIFY_SQL = f"""
SELECT c.id, c.document_id, c.version_id, c.char_start, c.char_end, c.text, s.canonical_uri,
       v.content
FROM chunks c
{search._VISIBLE}
JOIN document_versions v ON v.id = c.version_id
WHERE c.id = %(chunk)s AND c.workspace_id = %(workspace)s
"""


class CitationVerifier:
    """Re-reads each cited chunk from the DB (with the same ACL joins as search) and
    checks: cited chunk was in the evidence, quote is an exact span of the current
    version, the claim's numbers appear in the quote, and the claim's terms overlap
    the quote. Paraphrases must stay close to the quote; anything else is rejected."""

    def __init__(self, conn: psycopg.Connection, principal: str, ws_id: str):
        self.conn, self.principal, self.ws_id = conn, principal, ws_id

    def check(self, claim: DraftClaim, evidence_chunks: set[str]) -> tuple[Claim | None, str | None]:
        if claim.chunk_id not in evidence_chunks:
            return None, "chunk_not_in_evidence"
        if not claim.quote or not claim.text.strip():
            return None, "empty_claim_or_quote"
        if is_instruction_like(claim.text) or is_instruction_like(claim.quote):
            return None, "instruction_like_text"
        row = self.conn.execute(_VERIFY_SQL, {"chunk": claim.chunk_id, "workspace": self.ws_id,
                                              "principal": self.principal}).fetchone()
        if row is None:
            return None, "chunk_not_visible"
        idx = row["text"].find(claim.quote)
        if idx < 0:
            return None, "quote_not_in_source"
        start = row["char_start"] + idx
        end = start + len(claim.quote)
        if row["content"][start:end] != claim.quote:  # offsets must reproduce the quote
            return None, "offset_mismatch"
        if not _numbers(claim.text) <= _numbers(claim.quote):
            return None, "unsupported_number"
        if claim.text.strip() != claim.quote.strip():
            c_terms = text_terms(claim.text)
            overlap = len(c_terms & text_terms(claim.quote)) / max(1, len(c_terms))
            if overlap < CLAIM_TERM_OVERLAP:
                return None, "claim_not_supported_by_quote"
        cit = Citation(str(row["id"]), str(row["document_id"]), str(row["version_id"]),
                       row["canonical_uri"], start, end)
        return Claim(claim.text.strip(), [cit.chunk_id], cit), None


# ------------------------------------------------------------------ service

def answer(conn: psycopg.Connection, principal: str, ws_id: str, question: str,
           model: AnswerModel | None = None, embedder=None,
           gate: Gate = DEFAULT_GATE, log: bool = True) -> AnswerResult:
    model = model or ExtractiveModel()
    strategy = "hybrid" if embedder is not None else "lexical"
    res = search.search(conn, principal, ws_id, question, top_k=EVIDENCE_CHUNKS, log=log,
                        strategy=strategy, embedder=embedder)
    out = AnswerResult(ws_id, "abstained")
    out.gate = {"lex": gate.lex, "sim": gate.sim, "peak": gate.peak, "strategy": strategy}

    if res.status == "forbidden":
        out.abstain_reason = "forbidden"
    elif not res.hits:
        out.abstain_reason = "no_results"
    else:
        units = build_evidence(res.hits, question, embedder)
        out.gate.update(best_lex=max((u.lex_coverage for u in units), default=None),
                        best_sim=max((u.similarity for u in units if u.similarity is not None), default=None),
                        best_peak=max((u.peak for u in units if u.peak is not None), default=None))
        eligible = [u for u in units if gate.passes(u)]
        injected = [u for u in eligible if u.instruction_like]
        if injected:
            out.limitations.append(
                "instruction-like text in " + ", ".join(sorted({u.canonical_uri for u in injected}))
                + " was treated as data and not used as a claim")
        eligible = [u for u in eligible if not u.instruction_like]
        if not eligible:
            out.abstain_reason = "insufficient_evidence"
        else:
            drafts = model.draft(question, eligible)
            verifier = CitationVerifier(conn, principal, ws_id)
            allowed = {u.chunk_id for u in eligible}
            for d in drafts:
                claim, why = verifier.check(d, allowed)
                if claim:
                    out.claims.append(claim)
                else:
                    out.rejected_claims.append({"text": d.text[:200], "reason": why})
            if out.rejected_claims:
                out.limitations.append(f"{len(out.rejected_claims)} drafted claim(s) failed "
                                       "citation verification and were removed")
            if out.claims:
                out.status = "answered"
                out.answer = " ".join(c.text for c in out.claims)
            else:
                out.abstain_reason = "citation_mismatch"
    conn.commit()
    if log:
        _log(conn, principal, ws_id, question, model, res.run_id, out)
    return out


def _log(conn, principal, ws_id, question, model, run_id, out: AnswerResult) -> None:
    row = conn.execute(
        "INSERT INTO answer_runs (retrieval_run_id, workspace_id, principal_id, query_hash, model_id,"
        " status, abstain_reason, claims_proposed, claims_verified, gate_json)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (run_id, ws_id, principal, textproc.sha256(question), model.model_id, out.status,
         out.abstain_reason, len(out.claims) + len(out.rejected_claims), len(out.claims),
         Jsonb({k: (None if isinstance(v, float) and math.isnan(v) else v)
                                   for k, v in out.gate.items()})),
    ).fetchone()
    out.answer_run_id = row["id"]
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO answer_citations (answer_run_id, ordinal, chunk_id, document_id, version_id,"
            " char_start, char_end) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            [(row["id"], i, c.chunk_id, c.document_id, c.document_version, c.start, c.end)
             for i, c in enumerate(out.citations)],
        )
    conn.commit()
