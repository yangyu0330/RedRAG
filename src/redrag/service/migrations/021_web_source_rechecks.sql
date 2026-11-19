ALTER TABLE redrag.web_source_reviews
    ADD COLUMN prior_review_id text,
    ADD CHECK (prior_review_id <> review_id),
    ADD FOREIGN KEY (project_id,target_id,prior_review_id)
        REFERENCES redrag.web_source_reviews(project_id,target_id,review_id);

CREATE INDEX redrag_web_source_recheck_parent ON redrag.web_source_reviews (project_id,target_id,prior_review_id)
WHERE prior_review_id IS NOT NULL;
