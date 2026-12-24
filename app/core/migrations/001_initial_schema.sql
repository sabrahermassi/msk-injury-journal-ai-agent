-- The whole schema before migrations were numbered. Every statement is safe to run twice, because this file also runs
-- once on databases that already have these tables.

CREATE EXTENSION IF NOT EXISTS vector;

-- One row per note. The extracted fields are columns, so filters are plain SQL.
CREATE TABLE IF NOT EXISTS notes (
    id           BIGSERIAL PRIMARY KEY,
    user_id      TEXT NOT NULL DEFAULT 'demo',  -- whose note; every query filters on it (login comes in Project 4.2)
    content_hash TEXT NOT NULL,  -- fingerprint of the text
    text         TEXT NOT NULL,
    injury       TEXT,
    body_part    TEXT,
    severity     SMALLINT CHECK (severity BETWEEN 1 AND 10),
    cause        TEXT,
    note_date    DATE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_id, content_hash)  -- the same user can't save the same note twice
);

-- Fast filters: always by user first, then body part or date.
CREATE INDEX IF NOT EXISTS notes_user_body_part_idx ON notes (user_id, body_part);
CREATE INDEX IF NOT EXISTS notes_user_date_idx ON notes (user_id, note_date);

-- One row per chunk of a note: its place in the note, its text and its vector.
CREATE TABLE IF NOT EXISTS chunks (
    id           BIGSERIAL PRIMARY KEY,
    note_id      BIGINT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,  -- delete a note, its chunks go too
    position     INTEGER NOT NULL,  -- 0, 1, 2, ... order inside the note
    start_offset INTEGER NOT NULL,  -- where the chunk starts in notes.text (for highlighting citations)
    end_offset   INTEGER NOT NULL,
    text         TEXT NOT NULL,
    embedding    vector(768) NOT NULL,  -- nomic-embed-text gives 768 numbers
    embed_model  TEXT NOT NULL,
    UNIQUE (note_id, position, embed_model)  -- re-ingesting a note can't duplicate its chunks
);

-- Fast "closest vectors" search by cosine distance.
CREATE INDEX IF NOT EXISTS chunks_embedding_idx ON chunks USING hnsw (embedding vector_cosine_ops);
-- Fast "all chunks of this note".
CREATE INDEX IF NOT EXISTS chunks_note_id_idx ON chunks (note_id);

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

-- One row per question. IDs and numbers only: never the question, the note text, the quotes or the answer.
CREATE TABLE IF NOT EXISTS query_log (
    id                   BIGSERIAL PRIMARY KEY,
    request_id           UUID NOT NULL UNIQUE,  -- also sent back in the X-Request-ID header
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- search (P1), ask_notes (P2), agent (P4), eval (P3 harness), summary (the doctor summary highlights)
    feature              TEXT NOT NULL,
    user_id              TEXT NOT NULL,
    scope                TEXT CHECK (scope IN ('in_scope', 'out_of_scope', 'urgent')),
    chunk_ids            BIGINT[] NOT NULL DEFAULT '{}',  -- retrieved chunks, best first
    scores               REAL[] NOT NULL DEFAULT '{}',  -- their scores, same order
    -- how many chunks a score cutoff removed (0.65 before Project 4.1, none then, the MiniLM rerank cutoff since)
    dropped_by_threshold INTEGER,
    quote_check          TEXT CHECK (quote_check IN ('passed', 'retried', 'failed')),
    outcome              TEXT CHECK (outcome IN ('answered', 'refused', 'not_found', 'error', 'timeout',
                                             'needs_confirmation', 'needs_clarification')),
    input_tokens         INTEGER NOT NULL DEFAULT 0,  -- Ollama's prompt_eval_count, summed over the request
    output_tokens        INTEGER NOT NULL DEFAULT 0,  -- Ollama's eval_count, summed over the request
    retrieval_ms         INTEGER,
    generation_ms        INTEGER,
    total_ms             INTEGER,
    -- Eval rows only (filled by the eval harness; NULL for real questions):
    run_id               TEXT,  -- one eval run
    case_id              TEXT,  -- one golden question, e.g. g017
    search_mode          TEXT,  -- bm25, vector, hybrid, ...
    k                    INTEGER,  -- the k in hit rate@k and recall@k
    hit                  BOOLEAN,  -- a relevant chunk was in the top k
    recall               REAL,  -- share of the relevant passages found in the top k
    reciprocal_rank      REAL  -- 1 / rank of the first relevant chunk, 0 if none
);

-- ALTER, so databases created before these columns get them too: the LLM judge's verdict on a generated answer. Eval rows only.
ALTER TABLE query_log ADD COLUMN IF NOT EXISTS faithful BOOLEAN;  -- every claim is supported by the passages
ALTER TABLE query_log ADD COLUMN IF NOT EXISTS answer_relevant BOOLEAN;  -- it answers the question asked

-- A run waiting for the user (Run, Remember, Save, a clarifying question)
-- gets its own outcome instead of none. Replaces the CHECK rule of databases created before it.
ALTER TABLE query_log DROP CONSTRAINT IF EXISTS query_log_outcome_check;
ALTER TABLE query_log ADD CONSTRAINT query_log_outcome_check CHECK (outcome IN (
    'answered', 'refused', 'not_found', 'error', 'timeout', 'needs_confirmation', 'needs_clarification'));

-- Per-feature summaries look at recent rows of one feature; eval summaries group one run.
CREATE INDEX IF NOT EXISTS query_log_feature_time_idx ON query_log (feature, created_at);
CREATE INDEX IF NOT EXISTS query_log_run_idx ON query_log (run_id) WHERE run_id IS NOT NULL;

-- One row per confirmed write, keyed by its idempotency key.
-- It holds IDs and fingerprints only, never note text.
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

-- Long-term facts the user asked the agent to remember, across chats.
-- A fact is saved only after the user confirms it.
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

-- The only thing the askDatabase tool can read: no other user's rows, no chunks, no vectors, no other table.
-- security_barrier: a function in the reader's WHERE can't see rows the view filters out.
CREATE OR REPLACE VIEW journal WITH (security_barrier) AS
SELECT id, note_date, body_part, injury, cause, severity, text
FROM notes
WHERE user_id = 'demo';
