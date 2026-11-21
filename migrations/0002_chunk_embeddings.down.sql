ALTER TABLE retrieval_runs DROP COLUMN IF EXISTS params_json;
ALTER TABLE retrieval_runs DROP COLUMN IF EXISTS model_id;
DROP TABLE IF EXISTS retrieval_snapshots;
DROP TABLE IF EXISTS chunk_embeddings;
ALTER TABLE chunks DROP CONSTRAINT IF EXISTS chunks_id_workspace_key;
