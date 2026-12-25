-- askDatabase reads the notes of the user set for its query. No user set: no rows.
CREATE OR REPLACE VIEW journal WITH (security_barrier) AS
SELECT id, note_date, body_part, injury, cause, severity, text
FROM notes
WHERE user_id = current_setting('app.user_id', true);

-- The model writes the SQL: with set_config, one SELECT could name another user and read their notes.
REVOKE EXECUTE ON FUNCTION pg_catalog.set_config(text, text, boolean) FROM PUBLIC;
