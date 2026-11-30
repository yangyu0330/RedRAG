-- A sequence may need a normal control after restoration. Its space remains
-- locked until a second baseline readback confirms that control left it intact.
ALTER TABLE redrag.state_operations DROP CONSTRAINT state_operations_phase_check;
ALTER TABLE redrag.state_operations ADD CONSTRAINT state_operations_phase_check CHECK
  (phase IN ('preparing','prepared','sent','applied_confirmed','state_unknown','restore_pending','restored_check_pending','restored'));

CREATE TABLE redrag.state_sequences (
    project_id text NOT NULL,
    target_id text NOT NULL,
    sequence_id text NOT NULL,
    space_id text NOT NULL,
    operation_id text NOT NULL,
    family text NOT NULL CHECK (family IN ('F5','F6')),
    plan jsonb NOT NULL,
    fingerprint text NOT NULL,
    prior_sequence_id text,
    status text NOT NULL DEFAULT 'queued' CHECK
      (status IN ('queued','running','cleanup_required','completed','interrupted')),
    step text NOT NULL DEFAULT 'queued',
    reason text,
    result jsonb,
    query_limit integer NOT NULL CHECK (query_limit BETWEEN 3 AND 10),
    queries_used integer NOT NULL DEFAULT 0,
    run_seconds integer NOT NULL CHECK (run_seconds BETWEEN 10 AND 3600),
    started_at timestamptz,
    deadline_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz,
    PRIMARY KEY (project_id,sequence_id),
    UNIQUE (project_id,operation_id),
    FOREIGN KEY (project_id,target_id,space_id) REFERENCES redrag.state_spaces(project_id,target_id,space_id),
    FOREIGN KEY (project_id,prior_sequence_id) REFERENCES redrag.state_sequences(project_id,sequence_id)
);

CREATE TABLE redrag.state_sequence_requests (
    project_id text NOT NULL,
    sequence_id text NOT NULL,
    request_id text NOT NULL,
    step text NOT NULL,
    scope jsonb NOT NULL,
    account_id text NOT NULL,
    status text NOT NULL DEFAULT 'prepared' CHECK (status IN ('prepared','sent','observed','unknown')),
    observation jsonb,
    result jsonb,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    observed_at timestamptz,
    PRIMARY KEY (project_id,sequence_id,request_id),
    UNIQUE (project_id,sequence_id,step),
    FOREIGN KEY (project_id,sequence_id) REFERENCES redrag.state_sequences(project_id,sequence_id)
);
