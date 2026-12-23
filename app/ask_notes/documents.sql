-- Project 4.2, Medical PDFs: the document tables. Safe to run many times, and after schema.sql.
-- Additive only: a new table, new nullable columns, new indexes. Old note rows stay valid.

-- One row per uploaded PDF. The file itself is saved under data/docs/ (git-ignored); the patient's name is never stored.
CREATE TABLE IF NOT EXISTS documents (
    id            BIGSERIAL PRIMARY KEY,
    user_id       TEXT NOT NULL,  -- whose document; every query filters on it. No default: a save that forgets it fails
    file_hash     TEXT NOT NULL,  -- SHA-256 of the file: what makes two uploads the same document
    file_path     TEXT NOT NULL,  -- under data/docs/
    original_name TEXT NOT NULL,  -- the name the file was uploaded with; shown as the title
    page_count    INTEGER NOT NULL,
    doc_date      DATE,           -- the fields below are null when the PDF does not say
    doctor        TEXT,
    clinic        TEXT,
    diagnosis     TEXT,
    medications   TEXT,
    follow_ups    TEXT,
    body_part     TEXT,
    doc_type      TEXT CHECK (doc_type IN ('report', 'letter', 'lab_result')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_id, file_hash)  -- the same file twice adds nothing
);

ALTER TABLE documents ALTER COLUMN user_id DROP DEFAULT;  -- the first draft of this table had DEFAULT 'demo'

-- Fast filters: always by user first, then date or body part.
CREATE INDEX IF NOT EXISTS documents_user_date_idx ON documents (user_id, doc_date);
CREATE INDEX IF NOT EXISTS documents_user_body_part_idx ON documents (user_id, body_part);

-- A chunk now belongs to a note or to a document, so one search covers both.
-- delete a document, its chunks go too
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS document_id BIGINT REFERENCES documents(id) ON DELETE CASCADE;
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS page INTEGER;  -- the PDF page of the chunk, so a quote can show it
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS section_title TEXT;  -- the heading of the section a PDF chunk came from
ALTER TABLE chunks ALTER COLUMN note_id DROP NOT NULL;
ALTER TABLE chunks ALTER COLUMN start_offset DROP NOT NULL;  -- a PDF has no saved text to point into
ALTER TABLE chunks ALTER COLUMN end_offset DROP NOT NULL;

-- Exactly one owner, and offsets only for a note chunk.
ALTER TABLE chunks DROP CONSTRAINT IF EXISTS chunks_one_owner_check;
ALTER TABLE chunks ADD CONSTRAINT chunks_one_owner_check CHECK ((note_id IS NULL) <> (document_id IS NULL));
ALTER TABLE chunks DROP CONSTRAINT IF EXISTS chunks_offsets_check;
ALTER TABLE chunks ADD CONSTRAINT chunks_offsets_check CHECK (
    (note_id IS NOT NULL AND start_offset IS NOT NULL AND end_offset IS NOT NULL)
    OR (note_id IS NULL AND start_offset IS NULL AND end_offset IS NULL)
);

-- Re-reading a document can't duplicate its chunks (the same rule as notes: UNIQUE (note_id, position, embed_model)).
CREATE UNIQUE INDEX IF NOT EXISTS chunks_document_position_idx ON chunks (document_id, position, embed_model);
-- Fast "all chunks of this document". The vector index chunks_embedding_idx is reused as it is.
CREATE INDEX IF NOT EXISTS chunks_document_id_idx ON chunks (document_id);
