CREATE TABLE redrag.suite_members (
    project_id text NOT NULL REFERENCES redrag.web_projects ON DELETE CASCADE,
    username text NOT NULL REFERENCES redrag.web_users ON DELETE CASCADE,
    role text NOT NULL CHECK(role IN ('operator','viewer')),
    joined timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(project_id,username)
);
CREATE TABLE redrag.suite_invites (
    project_id text NOT NULL REFERENCES redrag.web_projects ON DELETE CASCADE,
    recipient text NOT NULL,
    role text NOT NULL CHECK(role IN ('operator','viewer')),
    token_hash bytea NOT NULL UNIQUE,
    expires timestamptz NOT NULL DEFAULT clock_timestamp()+interval '1 day',
    PRIMARY KEY(project_id,recipient)
);
CREATE TABLE redrag.suite_shares (
    project_id text NOT NULL,
    run_id text NOT NULL,
    recipient text NOT NULL REFERENCES redrag.web_users ON DELETE CASCADE,
    expires timestamptz NOT NULL DEFAULT clock_timestamp()+interval '7 days',
    PRIMARY KEY(project_id,run_id,recipient),
    FOREIGN KEY(project_id,run_id) REFERENCES redrag.suite_runs ON DELETE CASCADE
);
CREATE TABLE redrag.suite_alerts (
    alert_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id text NOT NULL REFERENCES redrag.web_projects ON DELETE CASCADE,
    run_id text,
    kind text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY(project_id,run_id) REFERENCES redrag.suite_runs ON DELETE CASCADE
);
CREATE INDEX suite_alert_list ON redrag.suite_alerts(project_id,alert_id DESC);
CREATE TABLE redrag.suite_seen (
    project_id text NOT NULL REFERENCES redrag.web_projects ON DELETE CASCADE,
    username text NOT NULL REFERENCES redrag.web_users ON DELETE CASCADE,
    latest bigint NOT NULL,
    PRIMARY KEY(project_id,username)
);
CREATE TABLE redrag.suite_ci (
    project_id text NOT NULL,
    device_id text NOT NULL,
    name text NOT NULL,
    token_hash bytea NOT NULL UNIQUE,
    approval text NOT NULL,
    can_queue boolean NOT NULL,
    expires timestamptz NOT NULL DEFAULT clock_timestamp()+interval '30 days',
    PRIMARY KEY(project_id,device_id,name),
    FOREIGN KEY(project_id,device_id,name) REFERENCES redrag.suite_cases ON DELETE CASCADE
);
CREATE TABLE redrag.suite_config (
    project_id text PRIMARY KEY REFERENCES redrag.web_projects ON DELETE CASCADE,
    cost_per_thousand integer CHECK(cost_per_thousand BETWEEN 0 AND 10000000),
    call_limit integer CHECK(call_limit BETWEEN 1 AND 1000000),
    plan_until timestamptz,
    sandbox_until timestamptz
);
CREATE TABLE redrag.suite_usage (
    project_id text NOT NULL REFERENCES redrag.web_projects ON DELETE CASCADE,
    run_id text NOT NULL,
    reserved integer NOT NULL,
    calls integer,
    tokens bigint,
    unknown_usage integer,
    price integer,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(project_id,run_id)
);
CREATE INDEX suite_cost_period ON redrag.suite_usage(project_id,created_at);
CREATE TABLE redrag.suite_tickets (
    ticket_id text PRIMARY KEY,
    project_id text NOT NULL REFERENCES redrag.web_projects ON DELETE CASCADE,
    topic text NOT NULL,
    code text NOT NULL,
    status text NOT NULL CHECK(status IN ('open','answered','closed')),
    reply text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX suite_support_inbox ON redrag.suite_tickets(status,updated_at);
