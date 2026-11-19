CREATE TABLE redrag.web_identity_targets (
    project_id text NOT NULL REFERENCES redrag.web_projects(project_id),
    target_id text NOT NULL,
    settings jsonb NOT NULL,
    control_fingerprint bytea NOT NULL CHECK (octet_length(control_fingerprint)=32),
    PRIMARY KEY (project_id,target_id),
    FOREIGN KEY (project_id,target_id) REFERENCES redrag.targets(project_id,target_id)
);

CREATE TABLE redrag.web_identity_accounts (
    project_id text NOT NULL,
    target_id text NOT NULL,
    account_id text NOT NULL,
    policy_id text NOT NULL,
    policy_revision text NOT NULL,
    identity_id text NOT NULL,
    secret_revision text NOT NULL,
    check_sequence bigint NOT NULL DEFAULT 0,
    checked_at timestamptz,
    check_status text CHECK (check_status IN ('verified','identity_mismatch','authentication_failed','identity_unavailable',
                                             'authentication_unverified','control_unverified','connection_profile_changed','credential_unavailable')),
    PRIMARY KEY (project_id,target_id,account_id),
    UNIQUE (project_id,target_id,policy_id,policy_revision,identity_id),
    FOREIGN KEY (project_id,target_id) REFERENCES redrag.web_identity_targets(project_id,target_id),
    FOREIGN KEY (project_id,target_id,policy_id,policy_revision)
        REFERENCES redrag.web_review_policies(project_id,target_id,policy_id,revision),
    FOREIGN KEY (project_id,target_id,account_id,secret_revision)
        REFERENCES redrag.vault_entries(project_id,target_id,secret_id,revision),
    CHECK ((checked_at IS NULL)=(check_status IS NULL))
);
