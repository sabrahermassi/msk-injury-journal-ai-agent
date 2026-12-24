-- The only thing the askDatabase tool can read: no other user's rows, no chunks, no vectors, no other table.
-- security_barrier: a function in the reader's WHERE can't see rows the view filters out.
CREATE OR REPLACE VIEW journal WITH (security_barrier) AS
SELECT id, note_date, body_part, injury, cause, severity, text
FROM notes
WHERE user_id = 'demo';
