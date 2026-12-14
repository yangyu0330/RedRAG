-- Historical summaries are separate from test samples, policies, runs and CI.
CREATE TABLE redrag.guided_features (
    project_id text NOT NULL,
    device_id text NOT NULL,
    declaration jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (project_id,device_id),
    FOREIGN KEY (project_id,device_id) REFERENCES redrag.guided_devices ON DELETE CASCADE
);
CREATE TABLE redrag.guided_prior_reports (
    project_id text NOT NULL,
    device_id text NOT NULL,
    record text NOT NULL,
    summary jsonb NOT NULL,
    imported_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (project_id,device_id,record),
    FOREIGN KEY (project_id,device_id) REFERENCES redrag.guided_devices ON DELETE CASCADE
);
