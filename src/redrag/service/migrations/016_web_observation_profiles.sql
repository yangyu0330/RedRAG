CREATE TABLE redrag.web_observation_profiles (
    project_id text NOT NULL,
    target_id text NOT NULL,
    profile_id text NOT NULL,
    epoch text NOT NULL,
    fingerprint text NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
    profile jsonb NOT NULL,
    PRIMARY KEY (project_id,target_id,profile_id,epoch),
    UNIQUE (project_id,target_id,fingerprint),
    FOREIGN KEY (project_id,target_id) REFERENCES redrag.web_identity_targets(project_id,target_id)
);

CREATE TABLE redrag.web_observation_policies (
    project_id text NOT NULL,
    target_id text NOT NULL,
    fingerprint text NOT NULL,
    policy_id text NOT NULL,
    policy_revision text NOT NULL,
    PRIMARY KEY (project_id,target_id,fingerprint,policy_id,policy_revision),
    FOREIGN KEY (project_id,target_id,fingerprint)
        REFERENCES redrag.web_observation_profiles(project_id,target_id,fingerprint),
    FOREIGN KEY (project_id,target_id,policy_id,policy_revision)
        REFERENCES redrag.web_review_policies(project_id,target_id,policy_id,revision)
);

CREATE INDEX redrag_web_observation_policies_lookup
    ON redrag.web_observation_policies(project_id,target_id,policy_id,policy_revision);
