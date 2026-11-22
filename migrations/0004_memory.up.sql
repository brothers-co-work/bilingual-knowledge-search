-- W6: approval-based memory lifecycle (plan §4 "Memory의 정확한 정의").
-- propose → review (approve/reject) → active → edit / archive / delete; TTL → expired;
-- conflicting approvals → needs_review (never "latest wins").

CREATE TABLE memory_items (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id     uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    type             text NOT NULL CHECK (type IN ('stable_preference', 'project_decision', 'working_context')),
    subject_key      text NOT NULL CHECK (subject_key ~ '^[a-z0-9][a-z0-9._-]*$'),
    statement        text NOT NULL CHECK (length(statement) BETWEEN 1 AND 2000),
    status           text NOT NULL DEFAULT 'proposed'
                     CHECK (status IN ('proposed', 'active', 'needs_review', 'archived', 'rejected', 'expired')),
    revision         integer NOT NULL DEFAULT 1 CHECK (revision >= 1),
    confidence_label text NOT NULL DEFAULT 'uncertain' CHECK (confidence_label IN ('confirmed', 'likely', 'uncertain')),
    proposer_kind    text NOT NULL CHECK (proposer_kind IN ('user', 'model')),
    proposed_by      uuid NOT NULL REFERENCES principals(id),
    reviewed_by      uuid REFERENCES principals(id),
    reviewed_at      timestamptz,
    review_note      text,
    expires_at       timestamptz,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, workspace_id),
    -- nothing becomes active without a recorded human review
    CHECK (status <> 'active' OR (reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL)),
    -- working context always has a TTL
    CHECK (type <> 'working_context' OR expires_at IS NOT NULL)
);
-- at most one *active* memory per subject: a second approval cannot silently replace the first
CREATE UNIQUE INDEX memory_one_active_per_subject ON memory_items (workspace_id, subject_key)
    WHERE status = 'active';

-- full audit trail: one row per change (statement edits bump `revision`)
CREATE TABLE memory_versions (
    memory_id   uuid NOT NULL REFERENCES memory_items(id) ON DELETE CASCADE,
    seq         integer NOT NULL,
    revision    integer NOT NULL,
    statement   text NOT NULL,
    status      text NOT NULL,
    change_kind text NOT NULL CHECK (change_kind IN ('proposed', 'approved', 'rejected', 'edited',
                  'archived', 'conflict', 'resolved', 'expired', 'source_deleted', 'duplicate')),
    editor      uuid REFERENCES principals(id),
    note        text,
    changed_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (memory_id, seq)
);

-- sources must be documents of the same workspace (composite FKs)
CREATE TABLE memory_sources (
    memory_id    uuid NOT NULL,
    workspace_id uuid NOT NULL,
    document_id  uuid NOT NULL,
    PRIMARY KEY (memory_id, document_id),
    FOREIGN KEY (memory_id, workspace_id) REFERENCES memory_items(id, workspace_id) ON DELETE CASCADE,
    FOREIGN KEY (document_id, workspace_id) REFERENCES documents(id, workspace_id)
);
CREATE INDEX memory_sources_document_idx ON memory_sources (document_id);

ALTER TABLE deletion_jobs DROP CONSTRAINT deletion_jobs_resource_type_check;
ALTER TABLE deletion_jobs ADD CONSTRAINT deletion_jobs_resource_type_check
    CHECK (resource_type IN ('document', 'memory'));
