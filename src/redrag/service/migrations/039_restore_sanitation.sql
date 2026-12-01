ALTER TABLE redrag.deployment_control
  ADD COLUMN restore_attempt text,
  ADD COLUMN restore_digest text,
  ADD COLUMN sanitized_at timestamptz;
ALTER TABLE redrag.deployment_control ADD CONSTRAINT restore_sanitation_shape CHECK (
  (restore_attempt IS NULL AND restore_digest IS NULL AND sanitized_at IS NULL) OR
  (restore_attempt IS NOT NULL AND restore_digest IS NOT NULL AND restore_attempt ~ '^[0-9a-f]{32}$' AND restore_digest ~ '^[0-9a-f]{64}$' AND sanitized_at IS NOT NULL)
);
