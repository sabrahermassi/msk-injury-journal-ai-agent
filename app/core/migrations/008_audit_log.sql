-- Who did what. Ids and names of actions only, never text from a note, a question, a file name or an email.
CREATE TABLE audit_log (
    id         BIGSERIAL PRIMARY KEY,
    at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    user_id    TEXT,  -- null: an unknown email, a deleted account
    action     TEXT NOT NULL,
    thing_id   TEXT,
    result     TEXT NOT NULL,
    request_id UUID NOT NULL
);
CREATE INDEX ON audit_log (user_id, at);
CREATE INDEX ON audit_log (at);

CREATE TRIGGER refuse_deleted_user BEFORE INSERT ON audit_log
    FOR EACH ROW EXECUTE FUNCTION refuse_deleted_user();

-- The app's user may only add and read. These two run as the owner and are the only deletes.
CREATE FUNCTION delete_audit_of(deleted TEXT) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM public.users WHERE id = deleted) THEN
        RAISE EXCEPTION 'the account still exists';
    END IF;
    DELETE FROM public.audit_log WHERE user_id = deleted;
END $$;

CREATE FUNCTION delete_old_audit() RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DELETE FROM public.audit_log WHERE at < now() - interval '1 year';
$$;

REVOKE ALL ON FUNCTION delete_audit_of(TEXT), delete_old_audit() FROM PUBLIC;
