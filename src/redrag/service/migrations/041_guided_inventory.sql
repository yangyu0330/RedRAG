-- Display metadata is independent of account observations and frozen policy.
CREATE TABLE redrag.guided_inventory (
    project_id text NOT NULL,
    device_id text NOT NULL,
    revision bigint NOT NULL DEFAULT 1,
    source jsonb NOT NULL,
    display jsonb NOT NULL,
    confirmed boolean NOT NULL DEFAULT false,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (project_id,device_id),
    FOREIGN KEY (project_id,device_id) REFERENCES redrag.guided_devices ON DELETE CASCADE
);
