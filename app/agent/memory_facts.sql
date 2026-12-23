-- Long-term facts the user asked the agent to remember, across chats.
-- Safe to run many times. A fact is saved only after the user confirms it.
CREATE TABLE IF NOT EXISTS memory_facts (
    id           BIGSERIAL PRIMARY KEY,
    user_id      TEXT NOT NULL,
    fact         TEXT NOT NULL,
    content_hash TEXT NOT NULL,  -- fingerprint of the fact: the same fact is saved once
    embedding    vector(768) NOT NULL,  -- for recall by meaning (nomic-embed-text)
    embed_model  TEXT NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_id, content_hash)
);
CREATE INDEX IF NOT EXISTS memory_facts_user_idx ON memory_facts (user_id);
