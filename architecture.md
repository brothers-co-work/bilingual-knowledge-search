# GENESIS Intelligence Engine — Architecture (v0.1, W1–W3 lexical baseline)

> Scope of this version: workspace ACL, versioned document ingest with hash dedupe,
> two-phase deletion, PostgreSQL full-text baseline and an offline evaluation harness.
> **Not in this version:** embeddings / vector / hybrid retrieval, LLM answering, memory
> cards, HTTP API, UI. See "Next tasks" in the README.

## 1. Pipeline (what exists today)

```text
explicitly chosen .md/.txt files  (CLI `import` or `seed-demo` fixtures only)
        │
        ▼
 ACL check: principal must be owner/editor of the target workspace
        │
 normalize (NFC, BOM, CRLF→LF, trailing spaces)  →  sha256
        │
 secret / PII scan  ── match ──► 'rejected' (log only; content never stored)
        │
 source = (workspace, canonical_uri)
        │
 same hash as current version? ── yes ──► 'unchanged' (log only)
        │ no
 document_versions (version_no n+1, full normalized content)
        │
 heading-aware chunking (exact char offsets into the version content)
        │
 chunks.fts = tsvector(title, weight A) || tsvector(body, weight B)
        │
        ▼
 search(principal, workspace, query)
   └ single SQL: chunks ⋈ documents(current version, not deleted)
                        ⋈ sources(consent granted)
                        ⋈ workspace_memberships(principal)   ← ACL inside the query
                 WHERE chunks.workspace_id = :workspace
```

Deletion is two-phase: `request_document_deletion` sets `deleted_at` and enqueues a
`deletion_jobs` row in one transaction (the document is unsearchable from that commit),
then `process_deletion_jobs` purges chunks and all stored versions and keeps a title-less
tombstone. The user's original file is never touched.

## 2. Data model (migration `0001_init`)

| table | purpose | invariants enforced in schema |
|---|---|---|
| `principals` | acting identities (no auth in v0.1) | unique handle |
| `workspaces` | `personal` / `business` spaces | `classification` CHECK |
| `workspace_memberships` | role per principal per workspace | role ∈ owner/editor/viewer |
| `sources` | one chosen file per (workspace, canonical_uri) | unique per workspace, `consent_state` |
| `documents` | logical document, `current_version_id`, `deleted_at` | ≤1 live document per source (partial unique index); `(source_id, workspace_id)` composite FK ⇒ a document can't point at another workspace's source |
| `document_versions` | immutable versions with normalized `content` + hash | composite FK `(document_id, workspace_id)` |
| `chunks` | `text == content[char_start:char_end]`, `fts` tsvector | composite FK `(version_id, workspace_id)`; GIN on `fts` |
| `import_logs` | every attempt: created / new_version / unchanged / rejected | — |
| `deletion_jobs` | scope, status, counts in `detail` | status CHECK |
| `retrieval_runs` | query **hash** only, result chunk ids, latency | raw query text not stored |
| `evaluations` | per-query scores per eval run | — |

`workspace_id` is denormalized onto versions and chunks and tied together by composite
foreign keys, so the workspace filter in search can never disagree with the document's
real workspace.

Deliberately deferred: `chunk_embeddings`, `memory_items`, `memory_versions`, `queries`
(plan §4). They belong to the vector and memory tasks and are added by later migrations.

## 3. Lexical search design

* PostgreSQL has no Korean parser. Every Hangul run is indexed whole **plus** its
  character bigrams (`검색은` → `검색은 검색 색은`); query words are reduced to bigrams.
  This makes particles (은/는/을/를) mostly harmless at the cost of some false positives.
* Latin tokens go through the `english` configuration (stemming + stopwords); Hangul
  through `simple`. The two tsqueries are OR-combined (`||`); ranking is `ts_rank`
  with the title weighted A and body B.
* Query tokens are restricted to `[a-z0-9]+` and Hangul syllables before they reach
  `to_tsquery`, and are passed as SQL literals via `psycopg.sql.Literal`.

## 4. Threat model (W1 deliverable, MVP scope)

| threat | control in v0.1 | gap / next |
|---|---|---|
| Personal ↔ Business leakage | membership join + workspace predicate inside the search SQL; composite FKs; tests incl. bypassing the Python pre-check | PostgreSQL RLS with a non-superuser app role |
| Lost membership still reading | role re-checked on every call, no caches | caches must key on (principal, ACL version) when added |
| Deleted data still retrievable | `deleted_at IS NULL` + current-version join; job purges chunks/versions | embeddings/caches/backups once they exist; backup retention notice |
| Secrets / PII ingested | regex guard rejects the whole file before storage | regexes are heuristic; add allowlist review step |
| Raw personal questions in logs | `retrieval_runs` stores sha256 only | salted hash if query-set inference becomes a concern |
| Prompt injection inside documents | documents are data; no LLM in v0.1. Fixture `vendor-email-prompt-injection-sample.md` kept for W5 tests | answer layer must quote, never execute |
| Silent bulk ingestion | only explicitly passed paths; `.md/.txt` only, ≤2 MB, no symlinks | consent UI per source |
| Impersonation | **none**: `--as` is trusted | real auth before any network exposure |

## 5. Data access, retention and deletion policy (GEN-001 draft)

* Only files a user explicitly passes are read. No crawling, no external accounts, no
  external embedding or LLM API calls.
* Stored: normalized text of each version, chunk text, tsvector, import logs, query hashes.
* Deletion removes the document from search at request commit; the job then deletes all
  chunks and versions. Logs keep the canonical URI and hash (not content) for audit.
* Backups: none are configured by this project. If the operator backs up the database,
  deleted content survives in backups until they expire — document this to users.

## 6. Evaluation

`eval/queries.v1.jsonl` — 50 queries: 15 single-fact, 10 multi-document, 10 temporal,
10 cross-lingual (KR question ↔ EN document and vice versa), 5 abstain (no evidence or
no permission). Relevance is document-level (`expected_sources` = canonical URIs) because
chunk ids change on re-import. Metrics: Recall@5, MRR@10, NDCG@10, abstain accuracy at
retrieval level (status ≠ ok), cross-workspace leaks, latency p50/p95.

`python -m genesis eval` rebuilds schema `genesis_eval` from scratch each run, so the
numbers are reproducible. Current baseline: `reports/baseline-lexical.md`.
