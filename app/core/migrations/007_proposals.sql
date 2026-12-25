-- Saves and queries waiting for Confirm. args and question hold health text: a row goes when the user decides, or after 24 hours.
CREATE TABLE proposals (
    user_id         TEXT NOT NULL,
    key             UUID NOT NULL,  -- the idempotency key on the card
    conversation_id UUID NOT NULL,
    tool            TEXT NOT NULL,
    args            JSONB NOT NULL,
    question        TEXT,           -- cleared when the user deletes a note, PDF or fact
    running_since   TIMESTAMPTZ,
    expires_at      TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (user_id, key)
);

CREATE TRIGGER refuse_deleted_user BEFORE INSERT OR UPDATE OF user_id ON proposals
    FOR EACH ROW EXECUTE FUNCTION refuse_deleted_user();
