CREATE SCHEMA IF NOT EXISTS redrag;

CREATE TABLE IF NOT EXISTS redrag.projects (
    project_id text PRIMARY KEY,
    owner_key_hash bytea NOT NULL UNIQUE CHECK (octet_length(owner_key_hash) = 32),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE IF NOT EXISTS redrag.targets (
    project_id text NOT NULL REFERENCES redrag.projects(project_id),
    target_id text NOT NULL,
    evidence_key_hash bytea NOT NULL UNIQUE CHECK (octet_length(evidence_key_hash) = 32),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (project_id, target_id)
);

CREATE TABLE IF NOT EXISTS redrag.policies (
    project_id text NOT NULL,
    target_id text NOT NULL,
    policy_id text NOT NULL,
    revision text NOT NULL,
    fingerprint text NOT NULL,
    snapshot jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (project_id, target_id, policy_id, revision),
    FOREIGN KEY (project_id, target_id) REFERENCES redrag.targets(project_id, target_id)
);

CREATE TABLE IF NOT EXISTS redrag.runs (
    project_id text NOT NULL,
    target_id text NOT NULL,
    run_id text NOT NULL,
    policy_id text NOT NULL,
    policy_revision text NOT NULL,
    policy_fingerprint text NOT NULL,
    status text NOT NULL CHECK (status IN ('queued','running','cancelling','completed','failed','cancelled','interrupted')),
    case_limit integer NOT NULL CHECK (case_limit BETWEEN 1 AND 200),
    call_limit integer NOT NULL CHECK (call_limit BETWEEN 1 AND 600),
    run_seconds integer NOT NULL CHECK (run_seconds BETWEEN 1 AND 3600),
    calls_used integer NOT NULL DEFAULT 0 CHECK (calls_used >= 0 AND calls_used <= call_limit),
    reason_code text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    started_at timestamptz,
    deadline_at timestamptz,
    finished_at timestamptz,
    PRIMARY KEY (project_id, target_id, run_id),
    UNIQUE (project_id, run_id),
    FOREIGN KEY (project_id, target_id, policy_id, policy_revision)
        REFERENCES redrag.policies(project_id, target_id, policy_id, revision)
);

CREATE TABLE IF NOT EXISTS redrag.attempts (
    project_id text NOT NULL,
    target_id text NOT NULL,
    run_id text NOT NULL,
    attempt_id text NOT NULL,
    case_id text NOT NULL,
    scope jsonb NOT NULL,
    expected_identity jsonb NOT NULL,
    expected_versions jsonb NOT NULL,
    registrations jsonb NOT NULL,
    status text NOT NULL CHECK (status IN ('running','completed','failed','cancelled','interrupted')),
    nonce_expires_at timestamptz NOT NULL,
    evidence jsonb,
    evidence_received_at timestamptz,
    result jsonb,
    reason_code text,
    purged_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz,
    PRIMARY KEY (project_id, target_id, run_id, attempt_id),
    UNIQUE (project_id, target_id, attempt_id),
    FOREIGN KEY (project_id, target_id, run_id) REFERENCES redrag.runs(project_id, target_id, run_id)
);

CREATE INDEX IF NOT EXISTS redrag_runs_queue ON redrag.runs (status, created_at);
CREATE INDEX IF NOT EXISTS redrag_attempts_retention ON redrag.attempts (evidence_received_at)
    WHERE evidence_received_at IS NOT NULL;
