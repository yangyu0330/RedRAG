CREATE TABLE IF NOT EXISTS redrag.control_challenges (
    project_id text NOT NULL,
    target_id text NOT NULL,
    run_id text NOT NULL,
    challenge_id text NOT NULL,
    challenge_value text,
    status text NOT NULL CHECK (status IN ('waiting','ready','verified','failed','interrupted')),
    expires_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (project_id,target_id,run_id),
    FOREIGN KEY (project_id,target_id,run_id) REFERENCES redrag.runs(project_id,target_id,run_id)
);
