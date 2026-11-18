CREATE TABLE redrag.web_archives (
    project_id text NOT NULL REFERENCES redrag.web_projects(project_id),
    archive_id text NOT NULL,
    target_id text NOT NULL,
    source_run_id text NOT NULL,
    source_attempt_id text NOT NULL,
    schema_version text NOT NULL CHECK (schema_version IN ('2.0','3.0')),
    fingerprint text NOT NULL,
    payload jsonb,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    purged_at timestamptz,
    PRIMARY KEY (project_id, archive_id),
    UNIQUE (project_id, target_id, source_attempt_id),
    CHECK ((payload IS NULL) = (purged_at IS NOT NULL))
);

CREATE INDEX redrag_web_archives_project ON redrag.web_archives(project_id, created_at DESC, archive_id);
CREATE INDEX redrag_web_archives_expiry ON redrag.web_archives(created_at) WHERE purged_at IS NULL;

CREATE TABLE redrag.web_review_policies (
    project_id text NOT NULL REFERENCES redrag.web_projects(project_id),
    target_id text NOT NULL,
    policy_id text NOT NULL,
    revision text NOT NULL,
    fingerprint text NOT NULL,
    snapshot jsonb NOT NULL,
    PRIMARY KEY (project_id, target_id, policy_id, revision)
);
