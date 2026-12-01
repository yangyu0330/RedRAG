-- Public profiles are immutable; legacy loopback fingerprints stay untouched.
CREATE TABLE redrag.web_public_connections (
    project_id text NOT NULL,
    target_id text NOT NULL,
    profile jsonb NOT NULL,
    fingerprint bytea NOT NULL CHECK (octet_length(fingerprint)=32),
    challenge text NOT NULL,
    verified_until timestamptz,
    revoked boolean NOT NULL DEFAULT false,
    PRIMARY KEY (project_id,target_id),
    FOREIGN KEY (project_id,target_id) REFERENCES redrag.web_identity_targets(project_id,target_id)
);
