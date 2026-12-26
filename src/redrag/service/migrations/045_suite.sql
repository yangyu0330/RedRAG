-- Each project lock serializes approvals, uploads, leases, and their signed results.
CREATE TABLE redrag.suite_inventory (
    project_id text NOT NULL,
    device_id text NOT NULL,
    revision text,
    manifest jsonb NOT NULL DEFAULT '{}',
    summary jsonb NOT NULL DEFAULT '{}',
    staging text,
    pending jsonb,
    touched timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(project_id, device_id),
    FOREIGN KEY(project_id, device_id) REFERENCES redrag.guided_devices ON DELETE CASCADE
);
CREATE TABLE redrag.suite_pages (
    project_id text NOT NULL,
    device_id text NOT NULL,
    bucket int NOT NULL CHECK (bucket BETWEEN 0 AND 127),
    checksum text NOT NULL,
    items jsonb NOT NULL,
    groups jsonb NOT NULL,
    fragments int NOT NULL,
    PRIMARY KEY(project_id, device_id, bucket, checksum),
    FOREIGN KEY(project_id, device_id) REFERENCES redrag.suite_inventory ON DELETE CASCADE
);
CREATE TABLE redrag.suite_cases (
    project_id text NOT NULL,
    device_id text NOT NULL,
    name text NOT NULL,
    proposal jsonb NOT NULL,
    plan jsonb,
    schedule_minutes integer,
    next_due timestamptz,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(project_id, device_id, name),
    FOREIGN KEY(project_id, device_id) REFERENCES redrag.suite_inventory ON DELETE CASCADE
);
CREATE TABLE redrag.suite_runs (
    project_id text NOT NULL,
    device_id text NOT NULL,
    run_id text NOT NULL,
    name text NOT NULL,
    plan jsonb NOT NULL,
    prior_id text,
    trigger text NOT NULL CHECK (trigger IN ('manual','schedule','ci')),
    status text NOT NULL CHECK (status IN ('queued','running','blocked','done','cancelled')),
    scope jsonb,
    packet jsonb,
    result jsonb,
    recovery jsonb,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    started_at timestamptz,
    finished_at timestamptz,
    PRIMARY KEY(project_id, run_id),
    FOREIGN KEY(project_id, device_id) REFERENCES redrag.suite_inventory ON DELETE CASCADE
);
CREATE UNIQUE INDEX suite_exclusive ON redrag.suite_runs(project_id)
    WHERE status IN ('running','blocked');
CREATE UNIQUE INDEX suite_waiting ON redrag.suite_runs(project_id, name)
    WHERE status='queued';
CREATE INDEX suite_recent ON redrag.suite_runs(project_id, created_at DESC);
CREATE INDEX suite_due ON redrag.suite_cases(next_due) WHERE next_due IS NOT NULL;
