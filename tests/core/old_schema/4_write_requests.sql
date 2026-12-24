-- One row per confirmed write, keyed by its idempotency key.
-- Safe to run many times. It holds IDs and fingerprints only, never note text.
CREATE TABLE IF NOT EXISTS write_requests (
    user_id         TEXT NOT NULL,
    idempotency_key UUID NOT NULL,
    tool            TEXT NOT NULL,
    args_hash       TEXT NOT NULL,  -- fingerprint of tool + arguments: the same key with other arguments is refused
    status          TEXT NOT NULL CHECK (status IN ('running', 'done')),
    result          TEXT,  -- the short result, like "Saved as note 42 (3 chunks)."
    started_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at     TIMESTAMPTZ,
    claim_id        UUID,  -- who owns the claim now: only the owner may finish or release it
    PRIMARY KEY (user_id, idempotency_key)  -- the database, not our code, makes a key run once
);

-- Tables made before claim_id existed get the column too.
ALTER TABLE write_requests ADD COLUMN IF NOT EXISTS claim_id UUID;
