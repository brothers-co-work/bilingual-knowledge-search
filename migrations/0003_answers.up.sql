-- W5: grounded answers. Logs outcome + citation pointers only (no question/answer text).

CREATE TABLE answer_runs (
    id               bigserial PRIMARY KEY,
    retrieval_run_id bigint REFERENCES retrieval_runs(id) ON DELETE SET NULL,
    workspace_id     uuid REFERENCES workspaces(id) ON DELETE CASCADE,
    principal_id     uuid REFERENCES principals(id),
    query_hash       text NOT NULL,
    model_id         text NOT NULL,
    status           text NOT NULL CHECK (status IN ('answered', 'abstained')),
    abstain_reason   text CHECK (abstain_reason IN
                       ('forbidden', 'no_results', 'insufficient_evidence', 'citation_mismatch')),
    claims_proposed  integer NOT NULL DEFAULT 0,
    claims_verified  integer NOT NULL DEFAULT 0,
    gate_json        jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at       timestamptz NOT NULL DEFAULT now(),
    CHECK ((status = 'abstained') = (abstain_reason IS NOT NULL))
);

CREATE TABLE answer_citations (
    answer_run_id bigint NOT NULL REFERENCES answer_runs(id) ON DELETE CASCADE,
    ordinal       integer NOT NULL,
    chunk_id      uuid NOT NULL,
    document_id   uuid NOT NULL,
    version_id    uuid NOT NULL,
    char_start    integer NOT NULL,
    char_end      integer NOT NULL,
    PRIMARY KEY (answer_run_id, ordinal)
);
CREATE INDEX answer_citations_document_idx ON answer_citations (document_id);
