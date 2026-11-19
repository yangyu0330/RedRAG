ALTER TABLE redrag.web_publication_reviews
    ADD COLUMN prior_review_id text,
    ADD CHECK (prior_review_id <> review_id),
    ADD FOREIGN KEY (project_id,target_id,prior_review_id)
        REFERENCES redrag.web_publication_reviews(project_id,target_id,review_id)
        ON DELETE SET NULL (prior_review_id);

CREATE INDEX redrag_web_publication_recheck_parent ON redrag.web_publication_reviews (project_id,target_id,prior_review_id)
WHERE prior_review_id IS NOT NULL;
