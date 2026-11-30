ALTER TABLE redrag.state_sequences ADD COLUMN identity_checks_reserved integer NOT NULL DEFAULT 0
  CHECK (identity_checks_reserved >= 0 AND identity_checks_reserved <= query_limit*2);
