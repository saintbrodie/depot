CREATE TABLE library_sets (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    owner_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name VARCHAR(160) NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    shared_with_team BOOLEAN NOT NULL DEFAULT 0,
    request_id VARCHAR(36) NOT NULL,
    request_digest VARCHAR(64) NOT NULL,
    UNIQUE(owner_id, request_id)
);
CREATE TABLE library_set_members (
    set_id VARCHAR(36) NOT NULL REFERENCES library_sets(id) ON DELETE CASCADE,
    library_id VARCHAR(36) NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    scan_job_id VARCHAR(36) REFERENCES background_jobs(id) ON DELETE SET NULL,
    PRIMARY KEY(set_id, library_id),
    UNIQUE(set_id, position)
);
CREATE INDEX ix_library_set_member_library ON library_set_members(library_id);
