-- 024/025 allowed only the original app-defined normal request to launch.
-- Planned execution retains one durable send reservation for each typed case.
ALTER TABLE redrag.web_source_reviews
    DROP CONSTRAINT web_source_reviews_check6,
    DROP CONSTRAINT web_source_reviews_check7,
    ADD CONSTRAINT web_source_planned_launch_scope CHECK (
        launch_started_at IS NULL OR coalesce(
            ((plan->>'case_id') IN ('source-review','document-use-review') AND access_pair_id IS NULL AND access_role IS NULL)
            OR ((plan->>'case_id')='access-allow' AND access_pair_id IS NOT NULL AND access_role='allow')
            OR ((plan->>'case_id')='access-deny' AND access_pair_id IS NOT NULL AND access_role='deny'),false)
    );
-- 027 already limits queued answer proofs to document-use and access-allow.
