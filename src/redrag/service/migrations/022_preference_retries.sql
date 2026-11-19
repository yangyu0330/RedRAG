ALTER TABLE redrag.targets ADD COLUMN preference_retry_enabled boolean NOT NULL DEFAULT false;

CREATE TABLE redrag.attempt_preference_retries (
    project_id text NOT NULL,
    target_id text NOT NULL,
    run_id text NOT NULL,
    attempt_id text NOT NULL,
    readback_id text NOT NULL,
    retry_id text NOT NULL,
    issued_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL,
    claimed_at timestamptz,
    outcome text CHECK (outcome IN ('applied', 'rejected')),
    observed_at timestamptz,
    receipt jsonb,
    PRIMARY KEY (project_id,target_id,run_id,attempt_id),
    UNIQUE (project_id,target_id,retry_id),
    FOREIGN KEY (project_id,target_id,run_id,attempt_id,readback_id)
        REFERENCES redrag.attempt_state_readbacks (project_id,target_id,run_id,attempt_id,readback_id),
    CHECK ((outcome IS NULL) = (observed_at IS NULL)),
    CHECK ((receipt IS NULL) = (observed_at IS NULL)),
    CHECK (observed_at IS NULL OR claimed_at IS NOT NULL)
);
