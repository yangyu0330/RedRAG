ALTER TABLE redrag.targets ADD COLUMN IF NOT EXISTS target_config_hash bytea;
ALTER TABLE redrag.targets ADD CONSTRAINT target_config_hash_length CHECK (target_config_hash IS NULL OR octet_length(target_config_hash) = 32);
