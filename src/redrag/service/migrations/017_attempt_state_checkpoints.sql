ALTER TABLE redrag.attempt_state_readbacks
    ADD COLUMN state_checkpoint jsonb,
    ADD COLUMN state_check text CHECK (state_check IN (
        'baseline_confirmed', 'restoration_confirmed', 'state_unconfirmed'
    )),
    ADD CHECK ((state_checkpoint IS NULL) = (state_check IS NULL)),
    ADD CHECK (state_checkpoint IS NULL OR (journal_status = 'applied' AND observed_at IS NOT NULL));
