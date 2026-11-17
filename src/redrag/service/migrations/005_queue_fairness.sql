CREATE TABLE IF NOT EXISTS redrag.scheduler_state (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    last_project_id text
);
INSERT INTO redrag.scheduler_state(singleton,last_project_id) VALUES (true,NULL)
    ON CONFLICT (singleton) DO NOTHING;
