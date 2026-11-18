CREATE INDEX redrag_attempts_uncertain_post
    ON redrag.attempts(project_id, target_id)
    WHERE target_post_started AND status IN ('failed','interrupted','cancelled');

CREATE INDEX redrag_runs_uncertain_post
    ON redrag.runs(project_id, target_id)
    WHERE unscoped_post_started AND status IN ('failed','interrupted','cancelled');

-- Dispatch markers survive worker restarts and evidence retention. Only a
-- completed local attempt supplies a known response for a scoped POST.
CREATE VIEW redrag.target_cleanup_required AS
WITH unconfirmed AS (
    SELECT project_id, target_id, run_id, attempt_id, finished_at, 'target_post_unconfirmed' AS reason
    FROM redrag.attempts
    WHERE target_post_started AND status IN ('failed','interrupted','cancelled')
    UNION ALL
    SELECT project_id, target_id, run_id, NULL::text, finished_at, 'unscoped_post_unconfirmed'
    FROM redrag.runs
    WHERE unscoped_post_started AND status IN ('failed','interrupted','cancelled')
)
SELECT destination.project_id, destination.target_id, pending.run_id, pending.attempt_id,
       pending.finished_at, pending.reason
FROM unconfirmed pending
JOIN redrag.targets source USING (project_id, target_id)
JOIN redrag.targets destination ON destination.project_id=source.project_id
    AND (destination.target_id=source.target_id OR destination.target_config_hash=source.target_config_hash);
