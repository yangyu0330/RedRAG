ALTER TABLE redrag.web_public_connections
    ADD COLUMN control_window_end timestamptz,
    ADD COLUMN control_calls integer NOT NULL DEFAULT 0 CHECK (control_calls BETWEEN 0 AND 12);
