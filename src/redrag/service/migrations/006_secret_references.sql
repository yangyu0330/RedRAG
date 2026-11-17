CREATE TABLE IF NOT EXISTS redrag.vault_nonces (
    key_fingerprint bytea NOT NULL CHECK (octet_length(key_fingerprint) = 32),
    nonce bytea NOT NULL CHECK (octet_length(nonce) = 12),
    PRIMARY KEY (key_fingerprint, nonce)
);

CREATE TABLE IF NOT EXISTS redrag.vault_entries (
    project_id text NOT NULL,
    target_id text NOT NULL,
    secret_id text NOT NULL,
    revision text NOT NULL,
    key_revision text NOT NULL,
    key_fingerprint bytea NOT NULL CHECK (octet_length(key_fingerprint) = 32),
    nonce bytea NOT NULL CHECK (octet_length(nonce) = 12),
    ciphertext bytea NOT NULL CHECK (octet_length(ciphertext) BETWEEN 17 AND 8208),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (project_id, target_id, secret_id, revision),
    FOREIGN KEY (project_id, target_id) REFERENCES redrag.targets(project_id, target_id),
    FOREIGN KEY (key_fingerprint, nonce) REFERENCES redrag.vault_nonces(key_fingerprint, nonce)
);
