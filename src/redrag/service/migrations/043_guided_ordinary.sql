-- No serialized functions, authentication secrets, URLs or free-text tasks.
CREATE TABLE redrag.guided_ordinary (
    project_id text NOT NULL,
    device_id text NOT NULL,
    instance text NOT NULL,
    offers jsonb NOT NULL,
    remaining integer NOT NULL CHECK (remaining BETWEEN 0 AND 12),
    phase text NOT NULL DEFAULT 'idle' CHECK (phase IN
        ('idle','queued','offered','started','finished','cancelled','interrupted','expired')),
    job text,
    chosen text,
    scope_key text,
    run_id text,
    request_id text,
    last_poll timestamptz NOT NULL DEFAULT clock_timestamp(),
    changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (project_id,device_id),
    FOREIGN KEY (project_id,device_id) REFERENCES redrag.guided_devices ON DELETE CASCADE
);
