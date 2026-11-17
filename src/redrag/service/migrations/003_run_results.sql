ALTER TABLE redrag.runs ADD COLUMN IF NOT EXISTS summary jsonb;
ALTER TABLE redrag.runs ADD COLUMN IF NOT EXISTS purged_at timestamptz;
