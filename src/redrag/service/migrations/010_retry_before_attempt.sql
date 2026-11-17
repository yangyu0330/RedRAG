ALTER TABLE redrag.retry_requests ALTER COLUMN prior_attempt_id DROP NOT NULL;
ALTER TABLE redrag.retry_requests ADD COLUMN IF NOT EXISTS closed_at timestamptz;
ALTER TABLE redrag.retry_requests ADD COLUMN IF NOT EXISTS closed_reason text;
UPDATE redrag.retry_requests q SET closed_at=clock_timestamp(),closed_reason='previous_run_ended'
FROM redrag.runs r WHERE (q.project_id,q.target_id,q.run_id)=(r.project_id,r.target_id,r.run_id)
AND q.consumed_at IS NULL AND q.closed_at IS NULL AND r.status IN ('failed','interrupted','cancelled','completed');
WITH ranked AS (
    SELECT project_id,target_id,run_id,retry_id,
           row_number() OVER (PARTITION BY project_id,target_id,run_id ORDER BY requested_at DESC,retry_id DESC) AS position
    FROM redrag.retry_requests WHERE consumed_at IS NULL AND closed_at IS NULL
)
UPDATE redrag.retry_requests q SET closed_at=clock_timestamp(),closed_reason='superseded_during_migration'
FROM ranked r WHERE (q.project_id,q.target_id,q.run_id,q.retry_id)=(r.project_id,r.target_id,r.run_id,r.retry_id) AND r.position>1;
DROP INDEX IF EXISTS redrag.redrag_retry_one_pending;
CREATE UNIQUE INDEX IF NOT EXISTS redrag_retry_one_pending ON redrag.retry_requests(project_id,target_id,run_id) WHERE consumed_at IS NULL AND closed_at IS NULL;
