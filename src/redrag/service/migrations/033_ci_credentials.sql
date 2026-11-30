CREATE TABLE redrag.ci_credentials (
    credential_id text PRIMARY KEY,
    token_hash bytea NOT NULL UNIQUE,
    project_id text NOT NULL REFERENCES redrag.projects(project_id),
    target_id text NOT NULL,
    kind text NOT NULL CHECK(kind IN ('sequence','source','publication','run')),
    template_record text NOT NULL,
    launch_limit integer NOT NULL CHECK(launch_limit BETWEEN 0 AND 20),
    launches_used integer NOT NULL DEFAULT 0,
    expires_at timestamptz NOT NULL,
    revoked boolean NOT NULL DEFAULT false,
    FOREIGN KEY(project_id,target_id) REFERENCES redrag.targets(project_id,target_id)
);
CREATE TABLE redrag.ci_launches (
    credential_id text NOT NULL REFERENCES redrag.ci_credentials(credential_id),
    operation_key text NOT NULL,
    app_version text NOT NULL,
    record_id text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(credential_id,operation_key)
);
