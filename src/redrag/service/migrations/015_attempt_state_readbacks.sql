ALTER TABLE redrag.targets ADD COLUMN readback_verifier bytea
    CHECK (octet_length(readback_verifier) = 32);

CREATE TABLE redrag.attempt_state_readbacks (
    project_id text NOT NULL,
    target_id text NOT NULL,
    run_id text NOT NULL,
    attempt_id text NOT NULL,
    readback_id text NOT NULL,
    requested_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL,
    observed_at timestamptz,
    journal_status text CHECK (journal_status IN ('applied', 'rejected', 'in_progress', 'unknown')),
    operation_revision bigint CHECK (operation_revision >= 0),
    current_revision bigint CHECK (current_revision >= 0),
    PRIMARY KEY (project_id, target_id, run_id, attempt_id, readback_id),
    FOREIGN KEY (project_id, target_id, run_id, attempt_id)
        REFERENCES redrag.attempts (project_id, target_id, run_id, attempt_id),
    CHECK ((journal_status IS NULL) = (observed_at IS NULL)),
    CHECK (CASE WHEN journal_status = 'applied' THEN operation_revision IS NOT NULL
              AND current_revision IS NOT NULL AND current_revision >= operation_revision
           ELSE operation_revision IS NULL END),
    CHECK (observed_at IS NOT NULL OR current_revision IS NULL)
);
