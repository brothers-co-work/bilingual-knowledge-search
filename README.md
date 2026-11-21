# GENESIS Intelligence Engine (v0.1: lexical baseline)

This is the first build of PROJECT GENESIS: a knowledge store that keeps Personal and Business workspaces apart. It covers the plan's roadmap W1–W2 and the lexical half of W3:

- Personal / Business **workspace ACL**, enforced inside the search SQL
- **Versioned documents** with sha256 dedupe: the same file imported 3 times gives 1 document and 1 version
- **Chunks** with exact citation offsets
- **Two-phase deletion** with `deletion_jobs`
- **PostgreSQL full-text baseline**, with Korean bigram indexing
- **Evaluation script** over 50 labeled queries
- 25 invented, non-sensitive Markdown fixtures in Korean and English (`fixtures/`)

Design, data model, threat model and data policy are in [architecture.md](architecture.md). The schema is in [migrations/0001_init.up.sql](migrations/0001_init.up.sql).

This project does not use the Mosaic or Revenue databases, makes no external API calls and reads no personal files.

## Requirements

- PostgreSQL 18 running locally. The plan targets 16+; only built-in full-text search is used, and pgvector is not needed yet. The `genesis_engine` database must exist.
- Python ≥ 3.12. Developed and tested on **Python 3.15.2**, which works because the only dependencies are `psycopg` (pure Python, using the system libpq) and `pytest`.

## Run it

```bash
cd genesis-engine
```

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

```bash
cp .env.example .env && set -a && source .env && set +a
```

The last step is optional. The defaults already point at `dbname=genesis_engine`, schema `genesis`.

Run the tests. They create and drop the schemas `genesis_test` and `genesis_test_migrations`:

```bash
.venv/bin/python -m pytest -v
```

Run the evaluation. It rebuilds schema `genesis_eval`, seeds the fixtures, and writes `reports/baseline-lexical.{md,json}`:

```bash
.venv/bin/python -m genesis eval
```

To try the CLI by hand, first create the schema and the demo world. That gives alice (owner of both workspaces), bob (business viewer) and carol (no access):

```bash
.venv/bin/python -m genesis seed-demo
```

```bash
.venv/bin/python -m genesis search --as alice --workspace alice-personal "김치찌개 끓이는 시간"
```

```bash
.venv/bin/python -m genesis search --as bob --workspace alice-personal "러닝"
```

The second search prints `status=forbidden`.

```bash
.venv/bin/python -m genesis import --as alice --workspace alice-personal path/to/note.md
```

```bash
.venv/bin/python -m genesis delete --as alice <document_id>
```

```bash
.venv/bin/python -m genesis process-deletions
```

`import` reads only the paths you give it: `.md`, `.markdown` or `.txt`, at most 2 MB, no symlinks. A file that looks like it contains a secret or a Korean resident registration number is rejected and nothing is stored. A path imported this way gets a `file://` absolute-path URI, so it is a different source from the `fixture://` copy created by `seed-demo`.

## Baseline result (lexical_pg_fts_v1, 50 queries, document-level relevance)

| category | n | Recall@5 | MRR@10 | NDCG@10 | abstain acc. |
|---|---|---|---|---|---|
| single_fact | 15 | 1.000 | 1.000 | 1.000 | — |
| multi_doc | 10 | 0.925 | 0.950 | 0.922 | — |
| temporal | 10 | 1.000 | 0.900 | 0.926 | — |
| cross_lingual | 10 | **0.000** | 0.000 | 0.000 | — |
| abstain | 5 | — | — | — | 1.000 |
| **overall** | 50 | 0.761 | 0.744 | 0.744 | 1.000 |

There were 0 cross-workspace leaks. Search latency was p50 ≈ 0.3 ms and p95 ≈ 0.4 ms on local PostgreSQL with 25 documents.

**How to read this:** lexical search only works when the question and the document share words in the same language. Every Korean question about an English note (and the reverse) fails, which is exactly the gap that vector search is meant to close. The high same-language scores are optimistic because of the limits listed below.

## Known limitations

1. **No authentication.** `--as <handle>` is trusted. ACL is enforced per call in SQL, but nothing proves who the caller is. Tests connect as a PostgreSQL superuser, so row-level security would be bypassed and is not used yet.
2. **The evaluation set is small and biased.** The fixtures and the 50 queries were written by the same author at the same time. Queries reuse document wording, and there is no tuning/validation split. Treat the scores as a regression floor, not a quality claim.
3. **Relevance is judged per document, not per chunk.** Chunk ids change on every import, so `expected_chunk_ids` from the plan are not used yet.
4. **Korean handling is approximate.** Character bigrams with no morphological analysis match more than they should. For example, `계획` matches any “…계획” document.
5. **Abstaining happens only at retrieval level.** "Abstain" means no rows were returned. There is no score threshold, so with OR semantics a weak partial match still counts as an answer. The 5/5 abstain result comes partly from the small corpus.
6. **Temporal questions are not date-aware.** `effective_at` is stored but not used in ranking. Temporal queries succeed only when the words differ between versions.
7. **Deletion covers what exists today**: chunks, versions and the full-text index. There are no embeddings, caches or backups yet, and the deletion scope lists them as `none_in_v0.1`. Import logs keep the URI and hash, never the content.
8. **Secret scanning is heuristic.** It uses regex patterns, so it has false negatives and occasional false positives.
9. Only Markdown and text files are supported. PDF parsing is not implemented.

## Next tasks

These are split out on purpose. None of them is implemented here.

1. **Vector baseline (GEN-006, part 1).** Add a migration `0002_chunk_embeddings` with a pgvector column of fixed dimension, plus `model_id` and `version`. Use a **local** multilingual embedding model so no text goes to an external API. bge-m3 is the plan's candidate. Run a vector-only evaluation on the same 50 queries.
   *Open decision:* local embedding stacks such as torch or sentence-transformers may not ship wheels for Python 3.15. This may need a Python 3.12/3.13 environment, which the user has to approve first.
2. **Hybrid retrieval with RRF (GEN-006, part 2).** Combine the lexical and vector ranks (RRF, k = 60) and store a retrieval snapshot per run. Compare lexical-only, vector-only and hybrid in one report, and split the queries into tuning and held-out sets. Add new queries written blind to the fixtures, plus chunk-level labels.
3. **Approval-based memory lifecycle (GEN-008).** Add `memory_items` and `memory_versions` with the flow propose → human review → commit → edit/archive/delete, with TTL, `needs_review` on conflicts, and workspace scoping. Include the 20-case memory evaluation set from plan §6. There is no automatic saving from chats.

After those, the backlog continues with grounded answers, a citation verifier and abstention (GEN-007, W5), and real authentication with a non-superuser role and PostgreSQL row-level security.

## Layout

```
genesis/         acl, importer, textproc, search, deletion, evaluate, demo, CLI (__main__)
migrations/      0001_init.{up,down}.sql
fixtures/        personal/ (12) and business/ (13) invented Markdown notes
eval/            queries.v1.jsonl (50 labeled queries)
reports/         output of `python -m genesis eval`
tests/           29 pytest tests (isolated schema)
```
