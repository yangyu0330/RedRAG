CREATE TABLE redrag.state_sequence_events (
    event_id bigserial PRIMARY KEY,
    project_id text NOT NULL,
    sequence_id text NOT NULL,
    kind text NOT NULL,
    data jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (project_id,sequence_id) REFERENCES redrag.state_sequences(project_id,sequence_id)
);
CREATE INDEX state_sequence_event_history ON redrag.state_sequence_events(project_id,sequence_id,event_id);
