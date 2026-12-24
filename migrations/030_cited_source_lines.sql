-- Each citation keeps the source lines its claim rests on (ADR-0036). Citations from
-- earlier runs keep a NULL quote; those runs store one quote per claim instead.
ALTER TABLE claim_evidence
    ADD COLUMN quote TEXT CHECK (quote IS NULL OR length(quote) > 0);

-- Selecting source lines is its own kind of model call.
ALTER TABLE llm_calls DROP CONSTRAINT llm_calls_kind_check;
ALTER TABLE llm_calls ADD CONSTRAINT llm_calls_kind_check
    CHECK (kind IN ('plan', 'evaluate', 'select', 'synthesize', 'judge', 'probe'));
