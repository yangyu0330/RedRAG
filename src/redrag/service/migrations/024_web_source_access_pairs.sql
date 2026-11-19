ALTER TABLE redrag.web_source_reviews
    ADD COLUMN access_pair_id text,
    ADD COLUMN access_role text CHECK (access_role IN ('allow','deny')),
    ADD CHECK ((access_pair_id IS NULL) = (access_role IS NULL)),
    ADD CHECK (access_pair_id IS NULL OR launch_started_at IS NULL);

CREATE UNIQUE INDEX redrag_web_source_access_pair_role
    ON redrag.web_source_reviews(project_id,target_id,fingerprint,access_pair_id,access_role)
    WHERE access_pair_id IS NOT NULL;
