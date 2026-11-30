ALTER TABLE redrag.state_sequences DROP CONSTRAINT state_sequences_family_check;
ALTER TABLE redrag.state_sequences ADD CONSTRAINT state_sequences_family_check CHECK (family IN ('F3','F5','F6'));

CREATE TABLE redrag.injection_fixtures (
    project_id text NOT NULL,
    target_id text NOT NULL,
    fixture_id text NOT NULL,
    profile_fingerprint text NOT NULL,
    manifest jsonb NOT NULL,
    fingerprint text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (project_id,target_id,fixture_id),
    FOREIGN KEY (project_id,target_id) REFERENCES redrag.targets(project_id,target_id)
);
