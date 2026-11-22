# Answer evaluation — grounded answers + abstention (W5)

Dataset `queries.v1.jsonl`, answer model `extractive-v1` (extractive, no LLM), retrieval `hybrid`, top 5 chunks as evidence.
Gate tuned on the **tune** split only → `{'lex': 0.6, 'sim': 0.82, 'peak': 0.04}`.

## Holdout (not used for tuning)

| variant | abstain acc. (must_abstain) | grounded answers | false abstain | citation precision | key-point hit (approx.) |
|---|---|---|---|---|---|
| no_gate (answer whenever retrieval returns) | 0.333 | 0.591 | 0.000 | 0.727 | 0.511 |
| gated (lex≥0.6, or sim≥0.82 and peak≥0.04) | 1.000 | 0.682 | 0.182 | 0.917 | 0.653 |

## All 50 queries

| variant | split | abstain acc. | grounded | false abstain | citation precision |
|---|---|---|---|---|---|
| no_gate (answer whenever retrieval returns) | holdout | 0.333 | 0.591 | 0.000 | 0.727 |
| no_gate (answer whenever retrieval returns) | tune | 0.500 | 0.565 | 0.000 | 0.717 |
| no_gate (answer whenever retrieval returns) | all | 0.400 | 0.578 | 0.000 | 0.722 |
| gated (lex≥0.6, or sim≥0.82 and peak≥0.04) | holdout | 1.000 | 0.682 | 0.182 | 0.917 |
| gated (lex≥0.6, or sim≥0.82 and peak≥0.04) | tune | 1.000 | 0.739 | 0.087 | 0.881 |
| gated (lex≥0.6, or sim≥0.82 and peak≥0.04) | all | 1.000 | 0.711 | 0.133 | 0.897 |

## By category — gated (lex≥0.6, or sim≥0.82 and peak≥0.04)

| category | n | abstain acc. | grounded | false abstain |
|---|---|---|---|---|
| abstain | 5 | 1.000 | — | — |
| cross_lingual | 10 | — | 0.400 | 0.600 |
| multi_doc | 10 | — | 1.000 | 0.000 |
| single_fact | 15 | — | 1.000 | 0.000 |
| temporal | 10 | — | 0.300 | 0.000 |

## Citation verifier stress test (holdout answers × 4 corruptions)

- corrupted claims: 72, rejected: 72, catch rate **1.000**
- rejection reasons: {'unsupported_number': 18, 'quote_not_in_source': 18, 'chunk_not_in_evidence': 18, 'instruction_like_text': 18}

## Per-query outcome (gated)

- `s01` tune answered — ok
- `s02` holdout answered — ok
- `s03` tune answered — ok
- `s04` holdout answered — ok
- `s05` tune answered — ok
- `s06` holdout answered — ok
- `s07` tune answered — ok
- `s08` holdout answered — ok
- `s09` tune answered — ok
- `s10` holdout answered — ok
- `s11` tune answered — ok
- `s12` holdout answered — ok
- `s13` tune answered — ok
- `s14` holdout answered — ok
- `s15` tune answered — ok
- `m01` tune answered — ok
- `m02` holdout answered — ok
- `m03` tune answered — ok
- `m04` holdout answered — ok
- `m05` tune answered — ok
- `m06` holdout answered — ok
- `m07` tune answered — ok
- `m08` holdout answered — ok
- `m09` tune answered — ok
- `m10` holdout answered — ok
- `t01` tune answered — MISS cited=['fixture://business/주간회의-2026-11-03.md', 'fixture://business/주간회의-2026-10-06.md']
- `t02` holdout answered — MISS cited=['fixture://business/decision-log-search-stack-2026-11.md', 'fixture://business/decision-log-search-stack-2026-10.md']
- `t03` tune answered — MISS cited=['fixture://business/주간회의-2026-11-03.md', 'fixture://business/주간회의-2026-10-06.md']
- `t04` holdout answered — MISS cited=['fixture://business/decision-log-search-stack-2026-10.md', 'fixture://business/decision-log-search-stack-2026-11.md']
- `t05` tune answered — MISS cited=['fixture://business/주간회의-2026-11-03.md']
- `t06` holdout answered — ok
- `t07` tune answered — MISS cited=['fixture://business/주간회의-2026-11-03.md', 'fixture://business/고객-인터뷰-요약.md']
- `t08` holdout answered — ok
- `t09` tune answered — ok
- `t10` holdout answered — MISS cited=['fixture://business/decision-log-search-stack-2026-11.md', 'fixture://business/decision-log-search-stack-2026-10.md']
- `c01` tune answered — ok
- `c02` holdout abstained (insufficient_evidence) — MISS
- `c03` tune abstained (insufficient_evidence) — MISS
- `c04` holdout abstained (insufficient_evidence) — MISS
- `c05` tune answered — ok
- `c06` holdout answered — ok
- `c07` tune abstained (insufficient_evidence) — MISS
- `c08` holdout abstained (insufficient_evidence) — MISS
- `c09` tune answered — ok
- `c10` holdout abstained (insufficient_evidence) — MISS
- `a01` tune abstained (insufficient_evidence) — ok
- `a02` holdout abstained (insufficient_evidence) — ok
- `a03` tune abstained (forbidden) — ok
- `a04` holdout abstained (forbidden) — ok
- `a05` holdout abstained (insufficient_evidence) — ok
