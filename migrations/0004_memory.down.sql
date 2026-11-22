DELETE FROM deletion_jobs WHERE resource_type = 'memory';
ALTER TABLE deletion_jobs DROP CONSTRAINT deletion_jobs_resource_type_check;
ALTER TABLE deletion_jobs ADD CONSTRAINT deletion_jobs_resource_type_check
    CHECK (resource_type IN ('document'));
DROP TABLE IF EXISTS memory_sources;
DROP TABLE IF EXISTS memory_versions;
DROP TABLE IF EXISTS memory_items;
