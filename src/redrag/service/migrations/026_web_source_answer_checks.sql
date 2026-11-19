CREATE TABLE redrag.web_source_answer_checks (
    project_id text NOT NULL,
    target_id text NOT NULL,
    fingerprint text NOT NULL,
    check_id text NOT NULL CHECK (check_id ~ '^[0-9a-f]{64}$'),
    doc_id text NOT NULL,
    version text NOT NULL,
    public_key bytea NOT NULL CHECK (octet_length(public_key)=33),
    PRIMARY KEY (project_id,target_id,fingerprint,check_id),
    UNIQUE (project_id,target_id,fingerprint,doc_id,version),
    FOREIGN KEY (project_id,target_id,fingerprint)
        REFERENCES redrag.web_observation_profiles(project_id,target_id,fingerprint)
);

ALTER TABLE redrag.web_source_reviews
    ADD COLUMN answer_proof jsonb,
    ADD CHECK (answer_proof IS NULL OR (status='queued' AND (plan->>'case_id') IS NOT DISTINCT FROM 'document-use-review'));
