-- W3/W4: vector embeddings per chunk + retrieval snapshots for hybrid search.
-- pgvector (0.8.x) is installed in schema `public`, which is on the search_path.

-- lets chunk_embeddings carry workspace_id with a composite FK, like versions/chunks
ALTER TABLE chunks ADD CONSTRAINT chunks_id_workspace_key UNIQUE (id, workspace_id);

-- Dimension is fixed in the column type. A model with another dimension needs a new
-- migration (new column or table) and a re-embed; model_id/model_version allow
-- dual-writing two models of the same dimension during a switch.
CREATE TABLE chunk_embeddings (
    chunk_id      uuid NOT NULL,
    workspace_id  uuid NOT NULL,
    model_id      text NOT NULL,
    model_version text NOT NULL,
    embedding     vector(768) NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (chunk_id, model_id),
    FOREIGN KEY (chunk_id, workspace_id) REFERENCES chunks(id, workspace_id) ON DELETE CASCADE
);
CREATE INDEX chunk_embeddings_hnsw_idx ON chunk_embeddings
    USING hnsw (embedding vector_cosine_ops);
CREATE INDEX chunk_embeddings_workspace_idx ON chunk_embeddings (workspace_id, model_id);

-- One row per returned result of a retrieval run: which chunk, at which rank, and the
-- component ranks that produced it. Ids and scores only, never text.
CREATE TABLE retrieval_snapshots (
    retrieval_run_id bigint NOT NULL REFERENCES retrieval_runs(id) ON DELETE CASCADE,
    rank             integer NOT NULL CHECK (rank >= 1),
    chunk_id         uuid NOT NULL,
    document_id      uuid NOT NULL,
    version_id       uuid NOT NULL,
    score            double precision NOT NULL,
    lexical_rank     integer,
    vector_rank      integer,
    vector_similarity double precision,
    PRIMARY KEY (retrieval_run_id, rank)
);
CREATE INDEX retrieval_snapshots_document_idx ON retrieval_snapshots (document_id);

ALTER TABLE retrieval_runs ADD COLUMN model_id text;
ALTER TABLE retrieval_runs ADD COLUMN params_json jsonb NOT NULL DEFAULT '{}'::jsonb;
