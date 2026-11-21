"""Retrieval evaluation: Recall@5, MRR@10, NDCG@10, abstain accuracy, leakage, latency.

Relevance is judged at *document* level (expected canonical URIs), because chunk
IDs are regenerated on every import. See architecture.md §Evaluation.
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


def run(conn: psycopg.Connection, dataset_path: Path = DEFAULT_DATASET,
        record: bool = True) -> dict:
    rows = load_dataset(dataset_path)
    run_id = str(uuid.uuid4())
    per_query = []
    for row in rows:
        principal = acl.principal_id(conn, row["principal"])
        ws_id = acl.workspace_id(conn, row["workspace"])
        res = search.search(conn, principal, ws_id, row["query"], top_k=10, log=False)
        ranked = res.ranked_documents()
        own_prefix = WORKSPACE_PREFIX[row["workspace"]]
        leaked = [u for u in ranked if not u.startswith(own_prefix)]
        scores = {
            "status": res.status,
            "ranked": ranked[:10],
            "latency_ms": round(res.latency_ms, 2),
            "leaked_sources": leaked,
        }
        if row["must_abstain"]:
            # Retrieval-level abstain: nothing returned (forbidden / no_results / no_terms).
            scores["abstain_correct"] = res.status != "ok"
        else:
            exp = row["expected_sources"]
            scores.update(recall_at_5=recall_at(ranked, exp, 5), mrr_at_10=mrr_at(ranked, exp, 10),
                          ndcg_at_10=ndcg_at(ranked, exp, 10))
        per_query.append({"id": row["id"], "category": row["category"], **scores})
        if record:
            conn.execute(
                "INSERT INTO evaluations (run_id, dataset_version, strategy, query_id,"
                " expected_sources, scores_json) VALUES (%s, %s, %s, %s, %s, %s)",
                (run_id, Path(dataset_path).stem, search.STRATEGY, row["id"],
                 Jsonb(row["expected_sources"]),
                 Jsonb({k: (None if isinstance(v, float) and math.isnan(v) else v)
                        for k, v in scores.items()})),
            )
    conn.commit()

    by_cat: dict[str, list[dict]] = defaultdict(list)
    for q in per_query:
        by_cat[q["category"]].append(q)

    def summarize(qs: list[dict]) -> dict:
        answerable = [q for q in qs if "recall_at_5" in q]
        abstain = [q for q in qs if "abstain_correct" in q]
        out = {"n": len(qs)}
        if answerable:
            out.update(recall_at_5=_mean([q["recall_at_5"] for q in answerable]),
                       mrr_at_10=_mean([q["mrr_at_10"] for q in answerable]),
                       ndcg_at_10=_mean([q["ndcg_at_10"] for q in answerable]))
        if abstain:
            out["abstain_accuracy"] = round(
                sum(q["abstain_correct"] for q in abstain) / len(abstain), 4)
        return out

    latencies = [q["latency_ms"] for q in per_query]
    return {
        "run_id": run_id,
        "dataset": Path(dataset_path).name,
        "strategy": search.STRATEGY,
        "overall": summarize(per_query),
        "by_category": {c: summarize(qs) for c, qs in sorted(by_cat.items())},
        "cross_workspace_leaks": sum(len(q["leaked_sources"]) for q in per_query),
        "latency_ms": {"p50": round(statistics.median(latencies), 2),
                       "p95": round(_p95(latencies), 2)},
        "queries": per_query,
    }


def to_markdown(report: dict) -> str:
    def fmt(v):
        return "—" if v is None else f"{v:.3f}"
    lines = [
        f"# Retrieval baseline — `{report['strategy']}`",
        "",
        f"Dataset `{report['dataset']}`, run `{report['run_id']}`. Document-level relevance.",
        "",
        "| category | n | Recall@5 | MRR@10 | NDCG@10 | abstain acc. |",
        "|---|---|---|---|---|---|",
    ]
    for name, s in [*report["by_category"].items(), ("**overall**", report["overall"])]:
        lines.append(f"| {name} | {s['n']} | {fmt(s.get('recall_at_5'))} | {fmt(s.get('mrr_at_10'))} "
                     f"| {fmt(s.get('ndcg_at_10'))} | {fmt(s.get('abstain_accuracy'))} |")
    lines += [
        "",
        f"- Cross-workspace leaked results: **{report['cross_workspace_leaks']}**",
        f"- Search latency p50 {report['latency_ms']['p50']} ms, p95 {report['latency_ms']['p95']} ms "
        "(retrieval only, local PostgreSQL)",
        "",
        "## Misses (answerable queries with Recall@5 < 1, or wrong abstain)",
        "",
    ]
    for q in report["queries"]:
        if q.get("recall_at_5", 1) < 1 or q.get("abstain_correct") is False:
            lines.append(f"- `{q['id']}` ({q['category']}): status={q['status']}, "
                         f"recall@5={q.get('recall_at_5', '—')}, top={q['ranked'][:3]}")
    return "\n".join(lines) + "\n"
