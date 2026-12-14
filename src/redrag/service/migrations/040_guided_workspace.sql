-- Installed routes are opt-in. The old personal SDK viewer never reads these tables.
CREATE TABLE redrag.web_user_recovery (
    username text PRIMARY KEY REFERENCES redrag.web_users(username) ON DELETE CASCADE,
    recovery_hash bytea NOT NULL CHECK (octet_length(recovery_hash) = 32)
);
CREATE TABLE redrag.guided_devices (
    project_id text NOT NULL REFERENCES redrag.web_projects(project_id) ON DELETE CASCADE,
    device_id text NOT NULL,
    token_hash bytea UNIQUE,
    public_key bytea NOT NULL CHECK (octet_length(public_key) = 33),
    state text NOT NULL CHECK (state IN ('pending', 'active', 'revoked')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    last_seen timestamptz,
    PRIMARY KEY (project_id, device_id),
    CHECK ((state = 'revoked' AND token_hash IS NULL)
        OR (state <> 'revoked' AND token_hash IS NOT NULL AND octet_length(token_hash) = 32))
);
CREATE UNIQUE INDEX guided_active_device ON redrag.guided_devices(project_id) WHERE state = 'active';

CREATE TABLE redrag.guided_tests (
    project_id text NOT NULL,
    device_id text NOT NULL,
    test_name text NOT NULL,
    version bigint NOT NULL DEFAULT 1,
    samples jsonb NOT NULL DEFAULT '{}',
    draft jsonb,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (project_id, device_id, test_name),
    FOREIGN KEY (project_id, device_id) REFERENCES redrag.guided_devices ON DELETE CASCADE
);
CREATE TABLE redrag.guided_runs (
    project_id text NOT NULL,
    device_id text NOT NULL,
    test_name text NOT NULL,
    run_id text NOT NULL,
    prior_id text,
    status text NOT NULL CHECK (status IN ('waiting','completed','cancelled')),
    frozen jsonb NOT NULL,
    attempts jsonb NOT NULL,
    changes jsonb NOT NULL DEFAULT '[]',
    change_note text,
    selected_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (project_id, run_id),
    FOREIGN KEY (project_id, device_id, test_name) REFERENCES redrag.guided_tests ON DELETE CASCADE,
    CHECK (run_id <> prior_id)
);
-- A prior_id can outlive the historical row. Its absence means comparison held.
CREATE UNIQUE INDEX guided_one_pending ON redrag.guided_runs(project_id, device_id, test_name) WHERE status='waiting';
CREATE INDEX guided_history ON redrag.guided_runs(project_id, device_id, test_name, created_at DESC);
