-- Accounts, sessions and one-time links.

CREATE TABLE users (
    id              TEXT PRIMARY KEY,  -- random
    email           TEXT UNIQUE CHECK (email = lower(email)),  -- may be empty: demo accounts have none
    password_hash   TEXT,              -- Argon2id
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    consent_at      TIMESTAMPTZ,
    consent_version TEXT
);

CREATE TABLE sessions (
    id_hash      TEXT PRIMARY KEY,  -- SHA-256 of the session id: the id itself is never stored
    user_id      TEXT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_used_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at   TIMESTAMPTZ NOT NULL
);

CREATE INDEX sessions_user_id_idx ON sessions (user_id);

CREATE TABLE login_links (
    code_hash  TEXT PRIMARY KEY,
    kind       TEXT NOT NULL CHECK (kind IN ('invite', 'reset')),
    user_id    TEXT REFERENCES users (id) ON DELETE CASCADE,
    expires_at TIMESTAMPTZ NOT NULL,
    used_at    TIMESTAMPTZ,
    CHECK ((kind = 'reset') = (user_id IS NOT NULL))  -- a reset names its user, an invite names none
);

-- A save that forgets its user is refused, instead of going to 'demo'.
ALTER TABLE notes ALTER COLUMN user_id DROP DEFAULT;
