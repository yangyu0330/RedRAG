CREATE TABLE redrag.web_publication_reviews (
    project_id text NOT NULL,
    target_id text NOT NULL,
    review_id text NOT NULL,
    policy_id text NOT NULL,
    policy_revision text NOT NULL,
    plan jsonb NOT NULL,
    result jsonb,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL DEFAULT clock_timestamp() + interval '1 hour',
    submitted_at timestamptz,
    PRIMARY KEY (project_id,target_id,review_id),
    FOREIGN KEY (project_id,target_id) REFERENCES redrag.web_identity_targets(project_id,target_id),
    FOREIGN KEY (project_id,target_id,policy_id,policy_revision)
        REFERENCES redrag.web_review_policies(project_id,target_id,policy_id,revision),
    CHECK ((result IS NULL) = (submitted_at IS NULL))
);

CREATE INDEX redrag_web_publication_review_scope ON redrag.web_publication_reviews
    (project_id,target_id,created_at DESC,review_id);
CREATE INDEX redrag_web_publication_review_retention ON redrag.web_publication_reviews (created_at);
