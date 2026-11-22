"""Retrieval evaluation: Recall@5, MRR@10, NDCG@10, abstain accuracy, leakage, latency.

Relevance is judged at *document* level (expected canonical URIs), because chunk
IDs are regenerated on every import. Each query carries a fixed `split`
(`tune` / `holdout`); the only tuned knob (vector `min_similarity`) is chosen on
`tune` and reported on `holdout`. See architecture.md §Evaluation.
"""
from __future__ import annotations

import json
import math
import statistics
import uuid
from collections import defaultdict
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from . import acl, search

DEFAULT_DATASET = Path(__file__).resolve().parent.parent / "eval" / "queries.v1.jsonl"
WORKSPACE_PREFIX = {"alice-personal": "fixture://personal/", "saebyeok-business": "fixture://business/"}
THRESHOLD_GRID = [None] + [round(0.70 + 0.01 * i, 2) for i in range(21)]  # 0.70 … 0.90


class CachedEmbedder:
    """Wraps an embedder so a grid search embeds each query once."""

    def __init__(self, inner):
        self.inner, self._cache, self._pcache = inner, {}, {}
        self.model_id, self.model_version = inner.model_id, inner.model_version

    def embed_query(self, text):
        if text not in self._cache:
            self._cache[text] = self.inner.embed_query(text)
        return self._cache[text]

    def embed_passages(self, texts):
        missing = [t for t in dict.fromkeys(texts) if t not in self._pcache]
        if missing:
            self._pcache.update(zip(missing, self.inner.embed_passages(missing)))
        return [self._pcache[t] for t in texts]


def load_dataset(path: Path = DEFAULT_DATASET) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def recall_at(ranked: list[str], expected: list[str], k: int) -> float:
    if not expected:
        return float("nan")
    return len(set(ranked[:k]) & set(expected)) / len(expected)


def mrr_at(ranked: list[str], expected: list[str], k: int) -> float:
    for i, uri in enumerate(ranked[:k], start=1):
        if uri in expected:
            return 1.0 / i
    return 0.0


def ndcg_at(ranked: list[str], expected: list[str], k: int) -> float:
    dcg = sum(1.0 / math.log2(i + 1) for i, u in enumerate(ranked[:k], start=1) if u in expected)
    ideal = sum(1.0 / math.log2(i + 1) for i in range(1, min(len(expected), k) + 1))
    return dcg / ideal if ideal else float("nan")


def _mean(xs: list[float]) -> float | None:
    xs = [x for x in xs if not math.isnan(x)]
    return round(sum(xs) / len(xs), 4) if xs else None


def _p95(xs: list[float]) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, math.ceil(0.95 * len(xs)) - 1)]


def score_queries(conn, rows: list[dict], strategy: str = "lexical", embedder=None,
                  min_similarity: float | None = None) -> list[dict]:
    out = []
    for row in rows:
        principal = acl.principal_id(conn, row["principal"])
        ws_id = acl.workspace_id(conn, row["workspace"])
        res = search.search(conn, principal, ws_id, row["query"], top_k=10, log=False,
                            strategy=strategy, embedder=embedder, min_similarity=min_similarity)
        ranked = res.ranked_documents()
        own = WORKSPACE_PREFIX[row["workspace"]]
        q = {"id": row["id"], "category": row["category"], "split": row.get("split", "all"),
             "status": res.status, "ranked": ranked[:10], "latency_ms": round(res.latency_ms, 2),
             "leaked_sources": [u for u in ranked if not u.startswith(own)]}
        if row["must_abstain"]:
            # Retrieval-level abstain: nothing returned (forbidden / no_results / no_terms).
            q["abstain_correct"] = res.status != "ok"
        else:
            exp = row["expected_sources"]
            q.update(recall_at_5=recall_at(ranked, exp, 5), mrr_at_10=mrr_at(ranked, exp, 10),
                     ndcg_at_10=ndcg_at(ranked, exp, 10))
        out.append(q)
    return out


def summarize(qs: list[dict]) -> dict:
    answerable = [q for q in qs if "recall_at_5" in q]
    abstain = [q for q in qs if "abstain_correct" in q]
    out: dict = {"n": len(qs)}
    if answerable:
        out.update(recall_at_5=_mean([q["recall_at_5"] for q in answerable]),
                   mrr_at_10=_mean([q["mrr_at_10"] for q in answerable]),
                   ndcg_at_10=_mean([q["ndcg_at_10"] for q in answerable]))
    if abstain:
        out["abstain_accuracy"] = round(sum(q["abstain_correct"] for q in abstain) / len(abstain), 4)
    return out


def objective(qs: list[dict]) -> float:
    """Per-query mean: Recall@5 for answerable queries, 1/0 for abstain queries."""
    vals = [q["recall_at_5"] if "recall_at_5" in q else float(q["abstain_correct"]) for q in qs]
    return sum(vals) / len(vals)


def tune_threshold(conn, rows, strategy, embedder) -> tuple[float | None, list[dict]]:
    tune_rows = [r for r in rows if r.get("split") == "tune"]
    trace, best = [], (None, -1.0)
    for t in THRESHOLD_GRID:
        obj = objective(score_queries(conn, tune_rows, strategy, embedder, t))
        trace.append({"min_similarity": t, "objective": round(obj, 4)})
        if obj > best[1] + 1e-9:  # ties keep the earlier (lower / no) threshold
            best = (t, obj)
    return best[0], trace


def strategy_report(conn, rows, strategy, embedder=None, min_similarity=None) -> dict:
    qs = score_queries(conn, rows, strategy, embedder, min_similarity)
    by_split: dict[str, list] = defaultdict(list)
    by_cat: dict[str, list] = defaultdict(list)
    for q in qs:
        by_split[q["split"]].append(q)
        by_cat[q["category"]].append(q)
    lat = [q["latency_ms"] for q in qs]
    return {
        "strategy": search.STRATEGIES[strategy],
        "model_id": embedder.model_id if (embedder and strategy != "lexical") else None,
        "min_similarity": min_similarity,
        "overall": summarize(qs),
        "by_split": {s: summarize(v) for s, v in sorted(by_split.items())},
        "by_category": {c: summarize(v) for c, v in sorted(by_cat.items())},
        "cross_workspace_leaks": sum(len(q["leaked_sources"]) for q in qs),
        "latency_ms": {"p50": round(statistics.median(lat), 2), "p95": round(_p95(lat), 2)},
        "queries": qs,
    }


def compare(conn: psycopg.Connection, embedder=None, dataset_path: Path = DEFAULT_DATASET,
            record: bool = True) -> dict:
    """Lexical, plus vector and hybrid when an embedder is given. Thresholds tuned on `tune`."""
    rows = load_dataset(dataset_path)
    run_id = str(uuid.uuid4())
    reports = {"lexical": strategy_report(conn, rows, "lexical")}
    tuning = {}
    if embedder is not None:
        cached = CachedEmbedder(embedder)
        for strat in ("vector", "hybrid"):
            t, trace = tune_threshold(conn, rows, strat, cached)
            tuning[strat] = {"chosen_min_similarity": t, "grid": trace}
            # final run uncached, so latency includes embedding the query
            reports[strat] = strategy_report(conn, rows, strat, embedder, t)
    if record:
        for rep in reports.values():
            for q in rep["queries"]:
                conn.execute(
                    "INSERT INTO evaluations (run_id, dataset_version, strategy, query_id,"
                    " expected_sources, scores_json) VALUES (%s, %s, %s, %s, %s, %s)",
                    (run_id, Path(dataset_path).stem, rep["strategy"], q["id"],
                     Jsonb(next(r["expected_sources"] for r in rows if r["id"] == q["id"])),
                     Jsonb({k: (None if isinstance(v, float) and math.isnan(v) else v)
                            for k, v in q.items()})),
                )
        conn.commit()
    return {"run_id": run_id, "dataset": Path(dataset_path).name, "rrf_k": search.DEFAULT_RRF_K,
            "candidates": search.DEFAULT_CANDIDATES, "tuning": tuning, "strategies": reports}


def run(conn: psycopg.Connection, dataset_path: Path = DEFAULT_DATASET, record: bool = True) -> dict:
    """Lexical-only report (v0.1 API, kept for the regression test)."""
    rep = compare(conn, None, dataset_path, record)
    out = rep["strategies"]["lexical"]
    out["run_id"], out["dataset"] = rep["run_id"], rep["dataset"]
    return out


def _fmt(v):
    return "—" if v is None else f"{v:.3f}"


def to_markdown(report: dict) -> str:
    strats = report["strategies"]
    lines = [
        "# Retrieval comparison — lexical vs vector vs hybrid",
        "",
        f"Dataset `{report['dataset']}` (50 queries, fixed tune/holdout split), run "
        f"`{report['run_id']}`. Document-level relevance. Hybrid = RRF(k={report['rrf_k']}) "
        f"over the top {report['candidates']} lexical and top {report['candidates']} vector chunks.",
        "",
    ]
    for name, t in report["tuning"].items():
        lines.append(f"- `{name}` min_similarity tuned on **tune** split only → "
                     f"`{t['chosen_min_similarity']}`")
    lines += ["", "## Headline (holdout split — not used for tuning)", "",
              "| strategy | n | Recall@5 | MRR@10 | NDCG@10 | abstain acc. | cross-lingual R@5 (all) |",
              "|---|---|---|---|---|---|---|"]
    for rep in strats.values():
        s = rep["by_split"].get("holdout", rep["overall"])
        cl = rep["by_category"].get("cross_lingual", {})
        lines.append(f"| {rep['strategy']} | {s['n']} | {_fmt(s.get('recall_at_5'))} | "
                     f"{_fmt(s.get('mrr_at_10'))} | {_fmt(s.get('ndcg_at_10'))} | "
                     f"{_fmt(s.get('abstain_accuracy'))} | {_fmt(cl.get('recall_at_5'))} |")
    lines += ["", "## All 50 queries", "",
              "| strategy | split | Recall@5 | MRR@10 | NDCG@10 | abstain acc. | leaks | p50 ms | p95 ms |",
              "|---|---|---|---|---|---|---|---|---|"]
    for rep in strats.values():
        for split, s in [*rep["by_split"].items(), ("all", rep["overall"])]:
            lines.append(f"| {rep['strategy']} | {split} | {_fmt(s.get('recall_at_5'))} | "
                         f"{_fmt(s.get('mrr_at_10'))} | {_fmt(s.get('ndcg_at_10'))} | "
                         f"{_fmt(s.get('abstain_accuracy'))} | {rep['cross_workspace_leaks']} | "
                         f"{rep['latency_ms']['p50']} | {rep['latency_ms']['p95']} |")
    cats = sorted(next(iter(strats.values()))["by_category"])
    lines += ["", "## Recall@5 by category (all queries; abstain column = abstain accuracy)", "",
              "| strategy | " + " | ".join(cats) + " |", "|---|" + "---|" * len(cats)]
    for rep in strats.values():
        cells = [_fmt(rep["by_category"][c].get("recall_at_5", rep["by_category"][c].get("abstain_accuracy")))
                 for c in cats]
        lines.append(f"| {rep['strategy']} | " + " | ".join(cells) + " |")
    lines += ["", "## Misses per strategy", ""]
    for rep in strats.values():
        misses = [q for q in rep["queries"]
                  if q.get("recall_at_5", 1) < 1 or q.get("abstain_correct") is False]
        lines.append(f"**{rep['strategy']}** ({len(misses)}): " + (", ".join(
            f"`{q['id']}`" + (f" r@5={q['recall_at_5']:.2f}" if "recall_at_5" in q else " (no abstain)")
            for q in misses) or "none"))
        lines.append("")
    return "\n".join(lines)
