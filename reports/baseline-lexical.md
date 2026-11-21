# Retrieval baseline — `lexical_pg_fts_v1`

Dataset `queries.v1.jsonl`, run `01009631-0f27-4433-b96b-27279b5c2549`. Document-level relevance.

| category | n | Recall@5 | MRR@10 | NDCG@10 | abstain acc. |
|---|---|---|---|---|---|
| abstain | 5 | — | — | — | 1.000 |
| cross_lingual | 10 | 0.000 | 0.000 | 0.000 | — |
| multi_doc | 10 | 0.925 | 0.950 | 0.922 | — |
| single_fact | 15 | 1.000 | 1.000 | 1.000 | — |
| temporal | 10 | 1.000 | 0.900 | 0.926 | — |
| **overall** | 50 | 0.761 | 0.744 | 0.744 | 1.000 |

- Cross-workspace leaked results: **0**
- Search latency p50 0.24 ms, p95 0.35 ms (retrieval only, local PostgreSQL)

## Misses (answerable queries with Recall@5 < 1, or wrong abstain)

- `m02` (multi_doc): status=ok, recall@5=0.75, top=['fixture://business/주간회의-2026-10-06.md', 'fixture://business/고객-인터뷰-요약.md', 'fixture://business/주간회의-2026-11-03.md']
- `m09` (multi_doc): status=ok, recall@5=0.5, top=['fixture://personal/제주-여행-계획.md', 'fixture://personal/일본어-공부-계획.md']
- `c01` (cross_lingual): status=no_results, recall@5=0.0, top=[]
- `c02` (cross_lingual): status=ok, recall@5=0.0, top=['fixture://personal/일본어-공부-계획.md']
- `c03` (cross_lingual): status=ok, recall@5=0.0, top=['fixture://personal/coffee-brewing-notes.md']
- `c04` (cross_lingual): status=no_results, recall@5=0.0, top=[]
- `c05` (cross_lingual): status=ok, recall@5=0.0, top=['fixture://business/데이터-보존-정책.md']
- `c06` (cross_lingual): status=ok, recall@5=0.0, top=['fixture://business/decision-log-search-stack-2026-10.md', 'fixture://business/decision-log-search-stack-2026-11.md', 'fixture://business/vendor-email-prompt-injection-sample.md']
- `c07` (cross_lingual): status=no_results, recall@5=0.0, top=[]
- `c08` (cross_lingual): status=no_results, recall@5=0.0, top=[]
- `c09` (cross_lingual): status=ok, recall@5=0.0, top=['fixture://personal/reading-notes-deep-focus.md', 'fixture://personal/garden-log-tomatoes.md', 'fixture://personal/meditation-journal-template.md']
- `c10` (cross_lingual): status=no_results, recall@5=0.0, top=[]
