ALTER TABLE redrag.web_source_reviews
    ADD CHECK (launch_started_at IS NULL OR (plan->>'case_id') IS NOT DISTINCT FROM 'source-review');
