-- A lease expiring never releases a test-space lock. Only a fenced readback does.
CREATE TABLE redrag.state_spaces (
    project_id text NOT NULL,
    target_id text NOT NULL,
    space_id text NOT NULL,
    endpoint_fingerprint text NOT NULL,
    contract jsonb NOT NULL,
    active_operation text,
    PRIMARY KEY (project_id,target_id,space_id),
    UNIQUE (endpoint_fingerprint,space_id),
    FOREIGN KEY (project_id,target_id) REFERENCES redrag.targets(project_id,target_id)
);

CREATE TABLE redrag.state_operations (
    project_id text NOT NULL,
    target_id text NOT NULL,
    space_id text NOT NULL,
    operation_id text NOT NULL,
    restore_id text NOT NULL UNIQUE,
    request jsonb NOT NULL,
    request_fingerprint text NOT NULL,
    baseline jsonb,
    generation bigint,
    phase text NOT NULL DEFAULT 'preparing' CHECK
      (phase IN ('preparing','prepared','sent','applied_confirmed','state_unknown','restore_pending','restored')),
    lease_token text,
    lease_until timestamptz,
    work_limit integer NOT NULL CHECK (work_limit BETWEEN 2 AND 40),
    work_used integer NOT NULL DEFAULT 0,
    recovery_used integer NOT NULL DEFAULT 0,
    cancelled boolean NOT NULL DEFAULT false,
    reason text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    restored_at timestamptz,
    PRIMARY KEY (project_id,operation_id),
    FOREIGN KEY (project_id,target_id,space_id)
      REFERENCES redrag.state_spaces(project_id,target_id,space_id)
);

CREATE TABLE redrag.state_operation_calls (
    project_id text NOT NULL,
    operation_id text NOT NULL,
    sequence integer NOT NULL,
    action text NOT NULL CHECK (action IN ('inspect','apply','status','restore')),
    outcome text NOT NULL DEFAULT 'pending' CHECK (outcome IN ('pending','confirmed','unknown')),
    readback jsonb,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (project_id,operation_id,sequence),
    FOREIGN KEY (project_id,operation_id) REFERENCES redrag.state_operations(project_id,operation_id)
);
