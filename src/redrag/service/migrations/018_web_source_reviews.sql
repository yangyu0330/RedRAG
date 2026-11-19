CREATE TABLE redrag.web_source_reviews (
    project_id text NOT NULL,
    target_id text NOT NULL,
    review_id text NOT NULL,
    fingerprint text NOT NULL,
    account_id text NOT NULL,
    scope jsonb NOT NULL,
    plan jsonb NOT NULL,
    trusted_identity jsonb NOT NULL,
    status text NOT NULL DEFAULT 'awaiting' CHECK (status IN ('awaiting','queued','reviewed','error','purged')),
    evidence jsonb,
    result jsonb,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL DEFAULT clock_timestamp() + interval '10 minutes',
    submitted_at timestamptz,
    PRIMARY KEY (project_id,target_id,review_id),
    FOREIGN KEY (project_id,target_id,fingerprint)
        REFERENCES redrag.web_observation_profiles(project_id,target_id,fingerprint),
    FOREIGN KEY (project_id,target_id,account_id)
        REFERENCES redrag.web_identity_accounts(project_id,target_id,account_id),
    CHECK ((status = 'queued') = (evidence IS NOT NULL)),
    CHECK ((status = 'reviewed') = (result IS NOT NULL)),
    CHECK ((status = 'awaiting') = (submitted_at IS NULL))
);

CREATE INDEX redrag_web_source_review_scope ON redrag.web_source_reviews(project_id,target_id,fingerprint,created_at DESC,review_id);
CREATE INDEX redrag_web_source_review_account ON redrag.web_source_reviews(project_id,target_id,account_id);
CREATE INDEX redrag_web_source_review_queue ON redrag.web_source_reviews(submitted_at,review_id) WHERE status='queued';
