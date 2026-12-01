CREATE TABLE redrag.web_login_windows (
    bucket bytea PRIMARY KEY CHECK (octet_length(bucket)=32),
    window_end timestamptz NOT NULL,
    calls integer NOT NULL CHECK (calls BETWEEN 1 AND 60)
);
