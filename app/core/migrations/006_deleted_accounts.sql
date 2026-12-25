-- A deleted account stays deleted: a save that was still running when it was deleted is refused.

CREATE TABLE deleted_users (
    id         TEXT PRIMARY KEY,  -- the deleted account's id, never its email. Not named user_id: a delete empties those
    deleted_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- The lock makes this wait for a delete under way, and makes a delete wait for this save.
CREATE FUNCTION refuse_deleted_user() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM 1 FROM public.users WHERE id = NEW.user_id FOR KEY SHARE;
    IF EXISTS (SELECT 1 FROM public.deleted_users WHERE id = NEW.user_id) THEN
        RAISE EXCEPTION 'this account was deleted' USING ERRCODE = 'foreign_key_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER refuse_deleted_user BEFORE INSERT OR UPDATE OF user_id ON notes
    FOR EACH ROW EXECUTE FUNCTION refuse_deleted_user();
CREATE TRIGGER refuse_deleted_user BEFORE INSERT OR UPDATE OF user_id ON documents
    FOR EACH ROW EXECUTE FUNCTION refuse_deleted_user();
CREATE TRIGGER refuse_deleted_user BEFORE INSERT OR UPDATE OF user_id ON query_log
    FOR EACH ROW EXECUTE FUNCTION refuse_deleted_user();
CREATE TRIGGER refuse_deleted_user BEFORE INSERT OR UPDATE OF user_id ON memory_facts
    FOR EACH ROW EXECUTE FUNCTION refuse_deleted_user();
CREATE TRIGGER refuse_deleted_user BEFORE INSERT OR UPDATE OF user_id ON write_requests
    FOR EACH ROW EXECUTE FUNCTION refuse_deleted_user();
