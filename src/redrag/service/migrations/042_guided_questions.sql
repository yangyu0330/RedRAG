-- Only keep template references bound to the last confirmed display data.
ALTER TABLE redrag.guided_inventory ADD COLUMN selected_questions jsonb NOT NULL DEFAULT '[]';
