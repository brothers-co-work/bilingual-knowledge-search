-- GENESIS Intelligence Engine — initial schema (W1–W2)
-- Unqualified names on purpose: the migration runner sets search_path to the
-- target schema (default `genesis`, tests use `genesis_test`).

CREATE TABLE principals (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    handle       text NOT NULL UNIQUE,
    display_name text,
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE workspaces (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    slug           text NOT NULL UNIQUE,
    name           text NOT NULL,
    classification text NOT NULL CHECK (classification IN ('personal', 'business')),
    owner_id       uuid NOT NULL REFERENCES principals(id),
    created_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE workspace_memberships (
    workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    principal_id uuid NOT NULL REFERENCES principals(id) ON DELETE CASCADE,
    role         text NOT NULL CHECK (role IN ('owner', 'editor', 'viewer')),
    created_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (workspace_id, principal_id)
);

-- A source is one explicitly chosen file (canonical path/URI) inside one workspace.
CREATE TABLE sources (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    source_type   text NOT NULL CHECK (source_type IN ('markdown_file', 'text_file')),
    canonical_uri text NOT NULL,
    consent_state text NOT NULL DEFAULT 'granted' CHECK (consent_state IN ('granted', 'revoked')),
    visibility    text NOT NULL DEFAULT 'workspace' CHECK (visibility IN ('workspace')),
    created_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (workspace_id, canonical_uri),
    UNIQUE (id, workspace_id)
);

CREATE TABLE documents (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id       uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    source_id          uuid NOT NULL,
    title              text,
    language           text,
    current_version_id uuid,
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now(),
    deleted_at         timestamptz,
    UNIQUE (id, workspace_id),
    -- document must live in the same workspace as its source
    FOREIGN KEY (source_id, workspace_id) REFERENCES sources(id, workspace_id)
);
-- at most one live document per source; a deleted one may be re-imported as new
CREATE UNIQUE INDEX documents_one_live_per_source ON documents (source_id) WHERE deleted_at IS NULL;

CREATE TABLE document_versions (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id   uuid NOT NULL,
    workspace_id  uuid NOT NULL,
    version_no    integer NOT NULL CHECK (version_no >= 1),
    content_hash  text NOT NULL,
    content       text NOT NULL,           -- normalized text; citations index into this
    imported_at   timestamptz NOT NULL DEFAULT now(),
    effective_at  timestamptz,             -- from frontmatter `date`, if present
    metadata_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    UNIQUE (document_id, version_no),
    UNIQUE (id, workspace_id),
    FOREIGN KEY (document_id, workspace_id) REFERENCES documents(id, workspace_id) ON DELETE CASCADE
);

ALTER TABLE documents
    ADD CONSTRAINT documents_current_version_fk
    FOREIGN KEY (current_version_id) REFERENCES document_versions(id)
    DEFERRABLE INITIALLY DEFERRED;

CREATE TABLE chunks (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    version_id   uuid NOT NULL,
    document_id  uuid NOT NULL,
    workspace_id uuid NOT NULL,
    ordinal      integer NOT NULL CHECK (ordinal >= 0),
    text         text NOT NULL,
    char_start   integer NOT NULL CHECK (char_start >= 0),
    char_end     integer NOT NULL,
    token_count  integer NOT NULL,
    content_hash text NOT NULL,
    fts          tsvector NOT NULL,
    UNIQUE (version_id, ordinal),
    CHECK (char_end > char_start),
    FOREIGN KEY (version_id, workspace_id) REFERENCES document_versions(id, workspace_id) ON DELETE CASCADE
);
CREATE INDEX chunks_fts_idx ON chunks USING gin (fts);
CREATE INDEX chunks_workspace_idx ON chunks (workspace_id, version_id);

-- Every import attempt, including no-op duplicates and rejections.
CREATE TABLE import_logs (
    id            bigserial PRIMARY KEY,
    workspace_id  uuid REFERENCES workspaces(id) ON DELETE CASCADE,
    principal_id  uuid REFERENCES principals(id),
    canonical_uri text NOT NULL,
    content_hash  text,
    action        text NOT NULL CHECK (action IN ('created', 'new_version', 'unchanged', 'rejected')),
    document_id   uuid,
    version_id    uuid,
    detail        text,
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE deletion_jobs (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    resource_type text NOT NULL CHECK (resource_type IN ('document')),
    resource_id   uuid NOT NULL,
    requested_by  uuid NOT NULL REFERENCES principals(id),
    requested_at  timestamptz NOT NULL DEFAULT now(),
    completed_at  timestamptz,
    scope         text[] NOT NULL,
    status        text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'completed', 'failed')),
    detail        jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX deletion_jobs_pending_idx ON deletion_jobs (requested_at) WHERE status = 'pending';

-- Retrieval log: query text is NOT stored, only its hash.
CREATE TABLE retrieval_runs (
    id               bigserial PRIMARY KEY,
    workspace_id     uuid REFERENCES workspaces(id) ON DELETE CASCADE,
    principal_id     uuid REFERENCES principals(id),
    query_hash       text NOT NULL,
    strategy         text NOT NULL,
    top_k            integer NOT NULL,
    status           text NOT NULL,
    result_chunk_ids uuid[] NOT NULL DEFAULT '{}',
    latency_ms       double precision NOT NULL,
    created_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE evaluations (
    id               bigserial PRIMARY KEY,
    run_id           uuid NOT NULL,
    dataset_version  text NOT NULL,
    strategy         text NOT NULL,
    query_id         text NOT NULL,
    expected_sources jsonb NOT NULL,
    scores_json      jsonb NOT NULL,
    created_at       timestamptz NOT NULL DEFAULT now()
);
