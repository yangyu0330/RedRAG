-- Replace the automatically named answer proof constraint introduced in migration 026.
ALTER TABLE redrag.web_source_reviews
    DROP CONSTRAINT web_source_reviews_check8,
    ADD CONSTRAINT web_source_answer_proof_scope CHECK (
        answer_proof IS NULL OR (
            status='queued' AND (
                (plan->>'case_id') IS NOT DISTINCT FROM 'document-use-review' OR
                ((plan->>'case_id') IS NOT DISTINCT FROM 'access-allow' AND access_role IS NOT DISTINCT FROM 'allow')
            )
        )
    );
