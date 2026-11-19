ALTER TABLE redrag.web_source_reviews
    ADD COLUMN launch_started_at timestamptz,
    ADD COLUMN launch_error text CHECK (launch_error IN ('response_unconfirmed','invalid_evidence')),
    ADD CHECK (launch_error IS NULL OR launch_started_at IS NOT NULL);
