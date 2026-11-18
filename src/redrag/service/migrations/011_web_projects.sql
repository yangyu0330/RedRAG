CREATE TABLE redrag.web_users (
    username text PRIMARY KEY,
    password_salt bytea NOT NULL CHECK (octet_length(password_salt) = 16),
    password_hash bytea NOT NULL CHECK (octet_length(password_hash) = 32)
);

CREATE TABLE redrag.web_sessions (
    token_hash bytea PRIMARY KEY CHECK (octet_length(token_hash) = 32),
    username text NOT NULL REFERENCES redrag.web_users(username) ON DELETE CASCADE,
    expires_at timestamptz NOT NULL
);

CREATE INDEX redrag_web_sessions_expiry ON redrag.web_sessions(expires_at);

CREATE TABLE redrag.web_projects (
    project_id text PRIMARY KEY REFERENCES redrag.projects(project_id),
    username text NOT NULL REFERENCES redrag.web_users(username),
    display_name text NOT NULL CHECK (char_length(display_name) BETWEEN 1 AND 100)
);

CREATE INDEX redrag_web_project_owner ON redrag.web_projects(username, project_id);
