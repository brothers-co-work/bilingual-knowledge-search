# Retrieval comparison — lexical vs vector vs hybrid

Dataset `queries.v1.jsonl` (50 queries, fixed tune/holdout split), run `25b93b76-9df3-48c0-bf1f-0313de32b6c9`. Document-level relevance. Hybrid = RRF(k=60) over the top 50 lexical and top 50 vector chunks.

- `vector` min_similarity tuned on **tune** split only → `0.77`
- `hybrid` min_similarity tuned on **tune** split only → `0.77`

## Headline (holdout split — not used for tuning)

| strategy | n | Recall@5 | MRR@10 | NDCG@10 | abstain acc. | cross-lingual R@5 (all) |
|---|---|---|---|---|---|---|
| lexical_pg_fts_v1 | 25 | 0.761 | 0.750 | 0.748 | 1.000 | 0.000 |
| vector_cosine_v1 | 25 | 0.943 | 0.827 | 0.865 | 0.333 | 0.800 |
| hybrid_rrf_v1 | 25 | 0.943 | 0.816 | 0.862 | 0.333 | 0.800 |

## All 50 queries

| strategy | split | Recall@5 | MRR@10 | NDCG@10 | abstain acc. | leaks | p50 ms | p95 ms |
|---|---|---|---|---|---|---|---|---|
| lexical_pg_fts_v1 | holdout | 0.761 | 0.750 | 0.748 | 1.000 | 0 | 0.36 | 0.46 |
| lexical_pg_fts_v1 | tune | 0.761 | 0.739 | 0.740 | 1.000 | 0 | 0.36 | 0.46 |
| lexical_pg_fts_v1 | all | 0.761 | 0.744 | 0.744 | 1.000 | 0 | 0.36 | 0.46 |
| vector_cosine_v1 | holdout | 0.943 | 0.827 | 0.865 | 0.333 | 0 | 35.64 | 57.67 |
| vector_cosine_v1 | tune | 0.957 | 0.935 | 0.940 | 1.000 | 0 | 35.64 | 57.67 |
| vector_cosine_v1 | all | 0.950 | 0.882 | 0.903 | 0.600 | 0 | 35.64 | 57.67 |
| hybrid_rrf_v1 | holdout | 0.943 | 0.816 | 0.862 | 0.333 | 0 | 34.79 | 51.17 |
| hybrid_rrf_v1 | tune | 0.957 | 0.837 | 0.870 | 1.000 | 0 | 34.79 | 51.17 |
| hybrid_rrf_v1 | all | 0.950 | 0.827 | 0.866 | 0.600 | 0 | 34.79 | 51.17 |

## Recall@5 by category (all queries; abstain column = abstain accuracy)

| strategy | abstain | cross_lingual | multi_doc | single_fact | temporal |
|---|---|---|---|---|---|
| lexical_pg_fts_v1 | 1.000 | 0.000 | 0.925 | 1.000 | 1.000 |
| vector_cosine_v1 | 0.600 | 0.800 | 0.975 | 1.000 | 1.000 |
| hybrid_rrf_v1 | 0.600 | 0.800 | 0.975 | 1.000 | 1.000 |

## Misses per strategy

**lexical_pg_fts_v1** (12): `m02` r@5=0.75, `m09` r@5=0.50, `c01` r@5=0.00, `c02` r@5=0.00, `c03` r@5=0.00, `c04` r@5=0.00, `c05` r@5=0.00, `c06` r@5=0.00, `c07` r@5=0.00, `c08` r@5=0.00, `c09` r@5=0.00, `c10` r@5=0.00

**vector_cosine_v1** (5): `m02` r@5=0.75, `c07` r@5=0.00, `c08` r@5=0.00, `a02` (no abstain), `a05` (no abstain)

**hybrid_rrf_v1** (5): `m02` r@5=0.75, `c07` r@5=0.00, `c08` r@5=0.00, `a02` (no abstain), `a05` (no abstain)
