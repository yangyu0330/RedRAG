-- No card data, bank account numbers or provider secrets.
CREATE TABLE redrag.suite_orders (
    order_id text PRIMARY KEY,
    project_id text NOT NULL REFERENCES redrag.web_projects ON DELETE CASCADE,
    mode text NOT NULL CHECK(mode IN ('sandbox','transfer')),
    amount integer NOT NULL CHECK(amount BETWEEN 1 AND 100000000),
    status text NOT NULL CHECK(status IN ('pending','paid','void','refunded','expired')),
    provider_ref bytea UNIQUE,
    refund_ref bytea UNIQUE,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires timestamptz NOT NULL DEFAULT clock_timestamp()+interval '1 day',
    paid_at timestamptz,
    refunded_at timestamptz,
    active_until timestamptz,
    CHECK ((status IN ('paid','refunded'))=(provider_ref IS NOT NULL AND paid_at IS NOT NULL AND active_until IS NOT NULL)),
    CHECK ((status='refunded')=(refund_ref IS NOT NULL AND refunded_at IS NOT NULL))
);
CREATE UNIQUE INDEX suite_single_order ON redrag.suite_orders(project_id,mode) WHERE status='pending';
CREATE INDEX suite_order_history ON redrag.suite_orders(project_id,created_at DESC);
