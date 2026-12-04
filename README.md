# Bilingual knowledge search

Search, grounded answers and approved memory over Korean and English notes, built on PostgreSQL and pgvector. A local embedding model does the vector work, so no text leaves the machine.

The sample corpus is 25 invented Markdown notes: the marketing files of a fictional tea subscription company (brand voice, a pricing test, a Q3 plan, customer interview notes, a postmortem) and a set of personal notes. Personal and business notes sit in separate workspaces, and every query is filtered by who is asking.

## What it does

- Imports Markdown and text files as versioned documents. The same file imported three times is one document with one version (sha256 dedupe). A file that looks like it holds a secret is refused.
- Splits documents into chunks with exact character offsets, so every citation points to a span.
- Retrieves three ways: PostgreSQL full-text search with Korean bigrams, pgvector cosine over `intfloat/multilingual-e5-base`, and a hybrid of the two with reciprocal rank fusion (k = 60).
- Answers with citations. An extractive answerer cites each claim, a verifier checks the citation against the chunk, and a gate decides when to abstain.
- Keeps memory only with approval: a fact is proposed, reviewed by a person and then committed, and it can expire, be edited or be deleted.
- Deletes in two phases, removing embeddings, retrieval snapshots and answer citations along with the document.
- Logs searches and answers as ids, ranks and scores, never as text.

## Results at a glance

Retrieval and answer numbers come from the holdout half of 50 labeled queries, which was not used for tuning.

| | Result |
|---|---|
| Retrieval | Recall@5 0.761 with full-text search, 0.943 with vector or hybrid |
| Korean to English and back | Cross-lingual Recall@5 over all 10 cross-lingual queries: 0.0 with full-text search, 0.8 with vector or hybrid |
| Answers | The abstain gate lifts abstain accuracy from 0.333 to 1.000 and citation precision from 0.727 to 0.917; false abstains rise from 0 to 0.182 |
| Memory | 25 of 25 scenarios pass, with zero wrong saves, stale reuse, leftovers after deletion or cross-workspace leaks |
| Isolation | 0 results leaked across workspaces in any strategy |

Full reports: [retrieval](reports/retrieval-comparison.md), [answers](reports/answer-eval.md), [memory](reports/memory-eval.md). Architecture, data model and threat model: [architecture.md](architecture.md).

## Python and model choice

- **Python 3.15.2 (system Homebrew), project venv only.** Every needed library installs from binary wheels on 3.15: torch 2.15.0 (cp315), sentence-transformers 6.3.0, transformers 5.24.0, tokenizers and safetensors (abi3). Python 3.13 was therefore **not** installed, and the system default Python was not changed.
- **Embedding model: `intfloat/multilingual-e5-base`**, a 768-dimension multilingual model. Only the safetensors weights, the tokenizer and the configs are downloaded from the official Hugging Face repository (about 1.1 GB) into `.models/`, which is gitignored.
  - The first candidate, bge-m3, is about 2.3 GB, over this project's 1–2 GB budget.
  - The vector dimension is fixed by `vector(768)` in `0002_chunk_embeddings`. Each row records `model_id` and `model_version` (the Hugging Face revision).
- Tests use a deterministic `HashEmbedder` for the SQL, ACL and deletion paths, so they need no model. One test uses the real model and is skipped when the model is not downloaded.

## Run it

```bash
cd genesis-engine
```

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

```bash
.venv/bin/python -m genesis download-model
```

The download is a one-time ~1.1 GB from Hugging Face. After that, everything runs offline.

```bash
cp .env.example .env && set -a && source .env && set +a
```

This step is optional. The defaults already point at `dbname=genesis_engine`, schema `genesis`.

Run the tests. They create and drop the schemas `genesis_test` and `genesis_test_migrations`:

```bash
.venv/bin/pytest -v
```

Run the evaluation. It rebuilds schema `genesis_eval`, seeds and embeds the fixtures, tunes on the tune split, and writes `reports/retrieval-comparison.{md,json}`:

```bash
.venv/bin/python -m genesis eval
```

To try the CLI by hand, first create the schema and the demo world. That gives alice (owner of both workspaces), bob (business viewer) and carol (no access):

```bash
.venv/bin/python -m genesis seed-demo
```

```bash
.venv/bin/python -m genesis search --as alice --workspace alice-personal "커피 내릴 때 물 온도"
```

`hybrid` is the default strategy. Add `--strategy lexical` or `--strategy vector` to compare, and `--min-similarity 0.77` to abstain on weak matches.

```bash
.venv/bin/python -m genesis search --as bob --workspace alice-personal "러닝"
```

This prints `status=forbidden`.

```bash
.venv/bin/python -m genesis import --as alice --workspace alice-personal path/to/note.md
```

New chunks are embedded automatically; add `--no-embed` to skip that.

```bash
.venv/bin/python -m genesis delete --as alice <document_id>
```

```bash
.venv/bin/python -m genesis process-deletions
```

`import` reads only the paths you give it: `.md`, `.markdown` or `.txt`, at most 2 MB, no symlinks. A file that looks like it contains a secret or a Korean resident registration number is rejected and nothing is stored. A path imported this way gets a `file://` absolute-path URI, so it is a different source from the `fixture://` copy created by `seed-demo`.

## Results: lexical vs vector vs hybrid

Recall is judged per document. The only tuned knob is `min_similarity`, the cosine similarity below which vector candidates are dropped. It was chosen on the **tune** split from a grid of 0.70–0.90 plus "none", and came out at **0.77** for both vector and hybrid. The table below reports the **holdout** split. Full tables are in [reports/retrieval-comparison.md](reports/retrieval-comparison.md).

| strategy (holdout, n = 25) | Recall@5 | MRR@10 | NDCG@10 | abstain acc. | cross-lingual Recall@5 (all 10) |
|---|---|---|---|---|---|
| lexical_pg_fts_v1 | 0.761 | 0.750 | 0.748 | 1.000 | 0.000 |
| vector_cosine_v1 (e5-base) | **0.943** | **0.827** | **0.865** | 0.333 | 0.800 |
| hybrid_rrf_v1 (k = 60) | **0.943** | 0.816 | 0.862 | 0.333 | 0.800 |

- Across all three strategies there were **0** cross-workspace leaked results.
- Search latency (p50 / p95) was 0.3 / 0.4 ms for lexical, 33 / 38 ms for vector and 32 / 36 ms for hybrid. The vector numbers are dominated by embedding the query on the CPU.

What this shows:
1. **Vector search closes the language gap.** Cross-lingual Recall@5 goes from 0.0 to 0.8. The two remaining misses are `c07` ("장애 원인 분석" against the English postmortem) and `c08` ("newsletter frequency" against Korean meeting notes).
2. **Hybrid search adds nothing measurable on this corpus.** Its recall equals vector-only and its MRR is slightly lower. With 25 short documents, vector search alone already finds almost everything. RRF should be re-checked on a larger, less self-similar corpus before it is made the default for quality reasons. For now it is the CLI default because it keeps exact-term matches, and it costs no extra latency beyond the query embedding.
3. **Abstaining is the weak point.** With the tuned threshold, vector and hybrid still return results for 2 of the 3 no-evidence questions on holdout ("제주 여행 일정" in the business workspace, and "quantum computing roadmap"). The threshold was tuned on only **one** no-evidence query in the tune split, so 0.77 is fragile. Raising it to 0.80 starts dropping correct answers. A cosine cutoff is not a reliable abstain signal, which is why the answer step has its own gate (see Results at a glance).

## Known limitations

1. **No authentication.** `--as <handle>` is trusted. ACL is enforced per call in SQL, but nothing proves who the caller is. Tests connect as a PostgreSQL superuser, so row-level security would be bypassed and is not used yet.
2. **The evaluation set is small and biased.** The fixtures and the 50 queries were written by the same author at the same time. The split is fixed and stratified by category, but the holdout set is still just 25 queries over the same 25 documents. Treat the numbers as a regression floor and a direction, not a quality claim.
3. **Relevance is judged per document, not per chunk.** Chunk ids change on every import, so `expected_chunk_ids` from the plan are not used yet.
4. **Korean lexical handling is approximate.** Character bigrams with no morphological analysis match more than they should.
5. **The abstain gate is tuned on few examples.** It reaches 1.000 abstain accuracy on holdout, but its thresholds come from the 25-query tune split, and false abstains rise to 0.182.
6. **Temporal questions are not date-aware.** `effective_at` is stored but not used in ranking.
7. **The embedding dimension is fixed at 768.** Switching to a model with another dimension, such as bge-m3 at 1024, needs a new migration and a re-embed. Embedding is synchronous and runs on the CPU; large imports will be slow.
8. **The HNSW index and ACL filters interact.** The vector query relies on `hnsw.iterative_scan = relaxed_order` so filtered results don't come back short. At this size PostgreSQL may not use the index at all. Recall versus an exact scan has not been measured at scale.
9. **Deletion covers** chunks, versions, the full-text index, embeddings and retrieval snapshot rows. There are no caches or backups yet. `retrieval_runs.result_chunk_ids` keeps the ids (not text) of deleted chunks.
10. **Secret scanning is heuristic.** It uses regex patterns. Only Markdown and text files are supported; PDF parsing is not implemented.

## Next steps

1. A harder evaluation: queries written without looking at the fixtures, chunk-level labels and a larger corpus, then RRF re-tested against vector-only, a reranker and bge-m3.
2. Real authentication with a non-superuser role and row-level security.

## Layout

```
genesis/         acl, importer, textproc, embeddings, search, answer, memory, deletion, evaluations, demo, CLI (__main__)
migrations/      0001_init to 0004_memory (.up/.down.sql)
fixtures/        personal/ (12) and business/ (13) invented Markdown notes
eval/            queries.v1.jsonl (50 labeled queries, `split` = tune | holdout)
reports/         retrieval, answer and memory evaluation reports
tests/           86 pytest tests, 2 of which need the downloaded model (isolated schema)
```
