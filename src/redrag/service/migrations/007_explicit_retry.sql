ALTER TABLE redrag.attempts ADD COLUMN IF NOT EXISTS target_post_started boolean;
UPDATE redrag.attempts SET target_post_started=true WHERE target_post_started IS NULL;
ALTER TABLE redrag.attempts ALTER COLUMN target_post_started SET DEFAULT false;
ALTER TABLE redrag.attempts ALTER COLUMN target_post_started SET NOT NULL;

ALTER TABLE redrag.runs ADD COLUMN IF NOT EXISTS unscoped_post_started boolean;
UPDATE redrag.runs SET unscoped_post_started=true WHERE unscoped_post_started IS NULL;
ALTER TABLE redrag.runs ALTER COLUMN unscoped_post_started SET DEFAULT false;
ALTER TABLE redrag.runs ALTER COLUMN unscoped_post_started SET NOT NULL;

CREATE TABLE IF NOT EXISTS redrag.retry_requests (
    project_id text NOT NULL,
    target_id text NOT NULL,
    run_id text NOT NULL,
    case_id text NOT NULL,
    retry_id text NOT NULL,
    prior_attempt_id text NOT NULL,
    prior_run_status text NOT NULL,
    prior_reason_code text,
    prior_finished_at timestamptz,
    requested_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    consumed_at timestamptz,
    PRIMARY KEY (project_id, target_id, run_id, retry_id),
    FOREIGN KEY (project_id, target_id, run_id, case_id) REFERENCES redrag.run_cases(project_id, target_id, run_id, case_id),
    FOREIGN KEY (project_id, target_id, run_id, prior_attempt_id) REFERENCES redrag.attempts(project_id, target_id, run_id, attempt_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS redrag_retry_one_pending ON redrag.retry_requests(project_id,target_id,run_id,case_id) WHERE consumed_at IS NULL;
