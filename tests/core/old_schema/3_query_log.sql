-- One row per question. IDs and numbers only: never the question, the note text, the quotes or the answer.
-- Safe to run many times: every statement uses IF NOT EXISTS.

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
