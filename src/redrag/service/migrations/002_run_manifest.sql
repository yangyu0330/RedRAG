CREATE TABLE IF NOT EXISTS redrag.run_cases (
    project_id text NOT NULL,
    target_id text NOT NULL,
    run_id text NOT NULL,
    case_id text NOT NULL,
    plan jsonb NOT NULL,
    plan_fingerprint text NOT NULL,
    PRIMARY KEY (project_id, target_id, run_id, case_id),
    FOREIGN KEY (project_id, target_id, run_id) REFERENCES redrag.runs(project_id, target_id, run_id)
);

CREATE TABLE IF NOT EXISTS redrag.run_sessions (
    project_id text NOT NULL,
    target_id text NOT NULL,
    run_id text NOT NULL,
    identity_id text NOT NULL,
    session_id text NOT NULL,
    PRIMARY KEY (project_id, target_id, run_id, identity_id),
    UNIQUE (project_id, target_id, run_id, session_id),
    FOREIGN KEY (project_id, target_id, run_id) REFERENCES redrag.runs(project_id, target_id, run_id)
);
