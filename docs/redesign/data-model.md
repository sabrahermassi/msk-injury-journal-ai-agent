# Data model

Every table, column, key and index in the app, who may read and write them, and how the schema changes.
Written by hand from the SQL files in the repo and the [system design](system-design.md). Items marked
**planned** are designed here and not built yet; the rest is built and tested.

## Overview

- **One database:** Postgres 17 with the pgvector extension (Docker, `pgvector/pgvector:pg17`), database `injury_ai`.
- **Twelve tables and one view:** `notes`, `chunks`, `documents`, `query_log`, `memory_facts`, `write_requests`, `users`, `sessions`, `login_links`, `deleted_users`, `proposals`, `audit_log`, and the view `journal`. One more table, `schema_migrations`, only records which [schema changes](#schema-changes) were applied.
- **A second database for evals:** `injury_eval` has the same schema. The golden runner loads the 80 synthetic notes there. Every eval that opens a database refuses any whose name does not end in `_eval`, except `measure_data`, which the owner runs on the real notes.
- **A third database for the Python tests:** `injury_test` has the same schema. The tests refuse any database whose name does not end in `_test`, and use their own reader, `injury_reader_test`, because Postgres users are shared by all databases on a server.
- **No real note text in git.** The notes and facts hold real health text, so `data/` and `.env` are git-ignored. `query_log` and `write_requests` hold ids, numbers and fingerprints only.
- **Not in the database:** conversation memory and paused questions live in the AI service's process. PDF files live on disk, in `data/docs/`.

```mermaid
erDiagram
    notes ||--o{ chunks : "has"
    documents ||--o{ chunks : "has"
    users ||--o{ sessions : "has"
    users |o--o{ login_links : "has"
```

- Foreign keys join `chunks` to `notes` and `documents`, and `sessions` and `login_links` to `users`. The other tables stand alone, tied to a person only by `user_id`.
- `journal` is a view over `notes` and holds no data of its own.

## Tables

The SQL is in `app/core/migrations/`, one numbered file per change.

### `notes`: one row per note

| Column | Type | Rules |
| --- | --- | --- |
| `id` | `BIGSERIAL` | Primary key. |
| `user_id` | `TEXT` | Not null, no default. Whose note it is. |
| `content_hash` | `TEXT` | Not null. Fingerprint (SHA-256) of the text. |
| `text` | `TEXT` | Not null. The note as written. |
| `injury`, `body_part`, `cause` | `TEXT` | Extracted at save time. Null when the note does not say. |
| `severity` | `SMALLINT` | Check: 1 to 10. Null when no pain level is stated. |
| `note_date` | `DATE` | Null when the note has no date line. |
| `created_at` | `TIMESTAMPTZ` | Not null, default `now()`. |

- **Unique:** `(user_id, content_hash)`. The same person cannot save the same note twice.
- **Indexes:** `(user_id, body_part)` and `(user_id, note_date)`, for the filters.

### `chunks`: one row per piece of a note or a PDF, with its vector

| Column | Type | Rules |
| --- | --- | --- |
| `id` | `BIGSERIAL` | Primary key. |
| `note_id` | `BIGINT` | Null for a PDF chunk. Foreign key to `notes(id)`, `ON DELETE CASCADE`: a deleted note takes its chunks with it. |
| `document_id` | `BIGINT` | Null for a note chunk. Foreign key to `documents(id)`, `ON DELETE CASCADE`. See "Document tables". |
| `page`, `section_title` | `INTEGER`, `TEXT` | Null for a note chunk. The PDF page and section a PDF chunk came from. |
| `position` | `INTEGER` | Not null. 0, 1, 2 ... order inside the note or document. |
| `start_offset`, `end_offset` | `INTEGER` | Set for a note chunk, null for a PDF chunk. Where the chunk sits in `notes.text`, used to show citations. |
| `text` | `TEXT` | Not null. |
| `embedding` | `vector(768)` | Not null. See "Vectors". |
| `embed_model` | `TEXT` | Not null. The model that made the vector. |

- **Check rules:** exactly one of `note_id` and `document_id` is set, and the offsets are set exactly when `note_id` is set.
- **Neighbours have no column.** The chunks of a document run 0, 1, 2 with no gap, so the neighbours of a chunk are `position - 1` and `position + 1` in the same document. The search header (type, date, doctor, section) is used for the vector only and is not stored in `text`.
- **Unique:** `(note_id, position, embed_model)` and `(document_id, position, embed_model)`. Saving a note or a document again cannot duplicate its chunks.
- **Indexes:** `hnsw (embedding vector_cosine_ops)` for closest-vector search, `(note_id)` for "all chunks of this note" and `(document_id)` for "all chunks of this document".
- **No `user_id` column:** a chunk belongs to a person through its note or its document. Every search joins `notes` (or `documents`) and filters on its `user_id`. The search behind askNotes joins both; the journal search and `searchNotes` join only `notes`, so they never return a PDF chunk.

### `query_log`: one row per question

Written by the agent's questions, the doctor summary highlights and the eval runs; MCP questions, note saves and PDF uploads write no row. **Ids and numbers only: never the question, the note text, the quotes or the answer.**

| Column | Type | Meaning |
| --- | --- | --- |
| `id` | `BIGSERIAL` | Primary key. |
| `request_id` | `UUID` | Not null, unique. FastAPI sends it back in the `X-Request-ID` header, but the TS API does not pass that header on to the page, and eval rows have no HTTP response. |
| `created_at` | `TIMESTAMPTZ` | Not null, default `now()`. |
| `feature` | `TEXT` | Not null. `search`, `ask_notes`, `agent`, `eval` or `summary` (the doctor summary highlights: the note ids read in `chunk_ids`, tokens, times and `quote_check`). No check rule, so no table change. |
| `user_id` | `TEXT` | Not null. |
| `scope` | `TEXT` | Check: `in_scope`, `out_of_scope` or `urgent`. |
| `chunk_ids`, `scores` | `BIGINT[]`, `REAL[]` | Retrieved chunks and their scores, best first. Both default to empty. |
| `dropped_by_threshold` | `INTEGER` | Chunks a score cutoff removed: the MiniLM rerank cutoff (`RERANK_CUTOFF`) since the PDF search step, none between Project 4.1 and then. 0 when a search ran and nothing was removed, null when the request did no search. |
| `quote_check` | `TEXT` | Check: `passed`, `retried` or `failed`. |
| `outcome` | `TEXT` | Check: `answered`, `refused`, `not_found`, `error`, `timeout`, `needs_confirmation`, `needs_clarification`. |
| `input_tokens`, `output_tokens` | `INTEGER` | Not null, default 0. Summed over the request. |
| `retrieval_ms`, `generation_ms`, `total_ms` | `INTEGER` | Timings. |
| `run_id`, `case_id`, `search_mode`, `k`, `hit`, `recall`, `reciprocal_rank`, `faithful`, `answer_relevant` | various | Eval rows only. Null for real questions. |

- **Indexes:** `(feature, created_at)` for per-feature summaries, and `(run_id)` where `run_id` is not null, for one eval run.

### `memory_facts`: long-term facts the user asked the agent to remember

| Column | Type | Rules |
| --- | --- | --- |
| `id` | `BIGSERIAL` | Primary key. |
| `user_id` | `TEXT` | Not null. |
| `fact` | `TEXT` | Not null. Saved only after the user presses Confirm. |
| `content_hash` | `TEXT` | Not null. The same fact is saved once. |
| `embedding` | `vector(768)` | Not null. For recall by meaning. |
| `embed_model` | `TEXT` | Not null. |
| `created_at` | `TIMESTAMPTZ` | Not null, default `now()`. |

- **Unique:** `(user_id, content_hash)`. **Index:** `(user_id)`. There is no vector index: a person has few facts, so a scan is fast.

### `write_requests`: one row per confirmed write

Holds ids and fingerprints only, never note text.

| Column | Type | Rules |
| --- | --- | --- |
| `user_id` | `TEXT` | Not null. |
| `idempotency_key` | `UUID` | Not null. Made when the confirm card is shown. |
| `tool` | `TEXT` | Not null. |
| `args_hash` | `TEXT` | Not null. Fingerprint of tool and arguments: the same key with other arguments is refused. |
| `status` | `TEXT` | Check: `running` or `done`. |
| `result` | `TEXT` | The short result, like "Saved as note 42 (3 chunks)." |
| `started_at`, `finished_at` | `TIMESTAMPTZ` | `started_at` not null, default `now()`. |
| `claim_id` | `UUID` | Who owns the claim now: only the owner may finish or release it. |

- **Primary key:** `(user_id, idempotency_key)`. The database, not the code, allows only one active claim per key.
- **Limit:** a claim left `running` for more than `STALE_AFTER_SECONDS` (300 s, `app/agent/writes.py`) is taken over by the next request, so a very slow first run and the takeover can both run the tool. 300 s is longer than any write takes.

### `journal`: the view the agent's SQL tool reads

```sql
CREATE VIEW journal WITH (security_barrier) AS
SELECT id, note_date, body_part, injury, cause, severity, text
FROM notes WHERE user_id = current_setting('app.user_id', true);
```

- Only the notes of the user set for the query. With no user set: no rows. No chunks, no vectors, no other table.
- **Who sets the user:** `read_as` in `app/agent/database.py`, with `SET LOCAL app.user_id`, which ends with the transaction. The model never sees or picks it.
- **The model's SQL can't change it:** `SET` can't run inside a `SELECT`, and only the admin may run `set_config`. Migration 003 takes that right from `PUBLIC`, and `setup_db` stops if anyone else has it.
- **It can't stop another user's query either:** migration 004 does the same for `pg_terminate_backend` and `pg_cancel_backend`.
- **Or lock everyone out:** all connections share one lock table, and one query could fill it with advisory locks. Migration 005 takes those functions from `PUBLIC`.
- `security_barrier` stops a function in the reader's `WHERE` from seeing rows the view hides.

### `user_id` on every row

- **Present on:** `notes`, `documents`, `query_log`, `memory_facts` and `write_requests`. `chunks` reach it through `notes` or `documents`.
- **Why:** login needed no new column: it existed, and every query already filtered on it.
- **The SQL tool:** the model writes that query, so the `journal` view does the filtering, not the query.
- **Where it comes from:** the session, looked up on every request (`CurrentUser` in `app/core/auth_router.py`), never the request itself. The terminal programs and the MCP server look up the email they are given. The evals have their own users: `golden` for the agent, `eval` for search. Every other function must be given the user, and `tests/test_user_id.py` refuses a default. The agent's tools are made for one user, and the model never sees or picks it.
- **Moving rows:** `app.core.accounts move-data` gives every row of one user to an account, in one transaction. It finds the tables by their `user_id` column, and leaves `sessions`, `login_links` and `audit_log` alone.
- **Deleting an account** (`app/ask_notes/delete_account.py`) removes this user's rows from every table with a `user_id`, their `users` row, and each PDF file no other user has, in one transaction. A file is renamed until the commit, then the database says whether it stays; startup settles any left over. `chunks` go with their note or document.
- **No default in the database:** `notes.user_id` has none, so a save that names no user is refused.

### Deleted accounts: `deleted_users`

Made by migration 006. A save that is still running when its account is deleted must not leave a row behind.

- `id` (the deleted account's id, never its email) and `deleted_at`. The column is not named `user_id`, so deleting an account does not empty it.
- The trigger `refuse_deleted_user` on `notes`, `documents`, `query_log`, `memory_facts` and `write_requests` refuses a row for an id in this table. It locks the `users` row first (`FOR KEY SHARE`), so a save and a delete wait for each other.
- A new table with a `user_id` needs that trigger or a foreign key to `users`: a test refuses one with neither.

### Accounts: `users`, `sessions`, `login_links`

Made by migration 002. Only the account code uses them (`app/core/accounts.py`).

```sql
CREATE TABLE users (
    id              TEXT PRIMARY KEY,                 -- random
    email           TEXT UNIQUE CHECK (email = lower(email)),
    password_hash   TEXT,                             -- Argon2id
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    consent_at      TIMESTAMPTZ,                      -- #239
    consent_version TEXT
);
CREATE TABLE sessions (
    id_hash      TEXT PRIMARY KEY,                    -- SHA-256 of the cookie's value
    user_id      TEXT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_used_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at   TIMESTAMPTZ NOT NULL                 -- 30 days after it was made
);
CREATE INDEX ON sessions (user_id);
CREATE TABLE login_links (
    code_hash  TEXT PRIMARY KEY,
    kind       TEXT NOT NULL CHECK (kind IN ('invite', 'reset')),
    user_id    TEXT REFERENCES users (id) ON DELETE CASCADE,
    expires_at TIMESTAMPTZ NOT NULL,
    used_at    TIMESTAMPTZ,
    CHECK ((kind = 'reset') = (user_id IS NOT NULL))
);
```

- `sessions` and `login_links` hold hashes, never the session id or the code itself.
- A reset link names a user. An invite link names none. A reset marks all of that user's other reset links as used too.
- Deleting a user deletes their sessions and reset links.
- Notes, documents, facts and logs have **no foreign key** to `users`: tests and evals use made-up users.
- `email` and `password_hash` may be empty. #238 adds `is_demo` and `is_template` to `users`: only those may have no email and no password.
- The service's user may read and change all three. The read-only user cannot reach them.

## Vectors

- **Columns:** `chunks.embedding` and `memory_facts.embedding`, both `vector(768)`. 768 is what `nomic-embed-text` produces.
- **Model name:** `embed_model` sits next to every vector. Search compares a question only with vectors made by the same model, and never mixes two models in one comparison.
- **Index:** `chunks_embedding_idx`, HNSW with cosine distance. The default search does not rank with it: it first keeps this user's chunks that pass the filters (`MATERIALIZED`, `app/ask_notes/retrieve.py`), then sorts all of them by distance. That is exact and never returns too few results, and it is fast enough for one person's journal. HNSW alone looks at about 40 nearest chunks and filters afterwards, so it could return fewer than asked.
- **One size:** the vector is the same size for every row, so a different embedding model with another size needs a new column and a re-embed of every chunk, not just new rows.
- **Question vectors** are never saved.
- **A vector cannot be turned back into text.** The text is saved next to it, and the vectors hold the same private information as the text, so they are never committed either.

## New for Project 4.1

### Already built

- **`query_log` grew in Project 3 and 4.1:** the eval columns, `faithful` and `answer_relevant`, and the outcomes `needs_confirmation` and `needs_clarification` (a run waiting for the user). The `summary` feature (doctor summary highlights) needed no table change.
- **`write_requests.claim_id`:** added after the first version, so an owner-only finish and release could be enforced.

### Document tables (Medical PDFs step)

The SQL is in migration 001. The upload writes to them, and the search below reads them.

`documents`: one row per uploaded PDF. The title shown is `original_name`; there is no separate title column.

| Column | Type | Rules |
| --- | --- | --- |
| `id` | `BIGSERIAL` | Primary key. |
| `user_id` | `TEXT` | Not null. |
| `file_hash` | `TEXT` | Not null. Fingerprint of the file. |
| `file_path` | `TEXT` | Not null. Under `data/docs/`, git-ignored. |
| `original_name` | `TEXT` | Not null. |
| `page_count` | `INTEGER` | Not null. |
| `doc_date` | `DATE` | Extracted. Null when the PDF does not say. |
| `doctor`, `clinic`, `diagnosis`, `medications`, `follow_ups`, `body_part`, `doc_type` | `TEXT` | Extracted, null when the PDF does not say. `doc_type` is `report`, `letter` or `lab_result`. The [PDF ingestion spec](pdf-ingestion-spec.md) says how each is read. The patient's name is never stored. |
| `created_at` | `TIMESTAMPTZ` | Not null, default `now()`. |

- **Unique:** `(user_id, file_hash)`. Uploading the same report twice does nothing.
- **The same document means the same file hash.** Title plus date is not used: two different reports can share both.
- **Indexes:** `(user_id, doc_date)` for the date filter and `(user_id, body_part)` for the body-part filter, the same two filters as `notes`.

`chunks` takes the PDF's chunks too, so one search covers notes and PDFs:

- `note_id` becomes nullable, and a new nullable `document_id` references `documents(id)` with `ON DELETE CASCADE`.
- A check rule: exactly one of `note_id` and `document_id` is set.
- A new nullable `page` column holds the PDF page of a chunk, so a quote can show its page.
- A new nullable `section_title` column holds the heading of the section a PDF chunk came from.
- `start_offset` and `end_offset` become nullable. They are set for a note chunk (its place in `notes.text`) and null for a PDF chunk: a PDF has no saved text to point into, so its citation shows the page, the section title and the quote. A check rule: the offsets are set exactly when `note_id` is set.
- A second unique rule `(document_id, position, embed_model)` keeps a re-ingested PDF from duplicating its chunks. A new index `(document_id)` serves "all chunks of this document"; the vector index is reused.
- **Re-reading a document with a better parser is not built.** Uploading the same file again adds chunks only when it has none for the current `EMBED_MODEL`. To re-read a PDF, delete it and upload it again, but **deleting is destructive**: your field corrections are lost, old citation links stop working (the new document gets a new id), and if the upload fails there is no saved record. Before you delete, note your corrections and make sure you still have the PDF. Generations (a new version live beside the old) are planned for Project 4.2 ([#225](https://github.com/sabrahermassi/msk-injury-journal-ai-agent/issues/225)).
- `documents` is in `WRITER_TABLES` (`app/ask_notes/setup_db.py`), so the service user can read and write it.
- **Why one table:** the best search, the vector index and the quote check already read `chunks`. A second chunks table would mean a second index and a merge of two result lists. The cost is a nullable foreign key and the check rule.
- **Code that changed with it (built):**
  - The vector and BM25 queries (`app/ask_notes/retrieve.py`, `app/rag_evals/bm25.py`) read two arms joined with `UNION ALL`: the user's notes (`notes.user_id`) and, when the caller asks (`documents=True`), the user's PDFs (`documents.user_id`). The best search asks; the agent's `searchNotes` tool and the journal list do not.
  - `RetrievedChunk` and `Citation` hold a `note_id` with offsets or a `document_id` with a page, a section title and the document's title, exactly one of the two. A note citation is written out as before.

### Planned: first-token time in `query_log`

- **Not added by the SLO step.** First-token time is measured by the golden runner and saved in its result files, not in `query_log`. The query log still has no first-token column.
- **If added:** `first_token_ms INTEGER`, null for answers that do not stream, filled by the agent route when its first text event goes out. It would let the first-token target be read for real questions with a `GROUP BY`, as the other timings are.

## Schema changes

- **Numbered files:** one SQL file per change in `app/core/migrations/` (`001_...sql`, `002_...sql`). `setup_db` applies the ones a database does not have yet, in number order, then creates the database users. Users are not in a migration, because their passwords come from the settings.
- **Migration 001** is the whole schema from before the files were numbered. Every statement in it is safe to run twice, so it also runs on a database that already has the tables, and keeps the rows.
- **The record:** the table `schema_migrations`, described below. Only the admin reads or writes it.
- **Rules:**
  - Forward only. A mistake is fixed by a new file, never by editing one that was applied.
  - A test checks each change on a fresh database and on one from before the change.
  - A file holds no `BEGIN` or `COMMIT`: the runner opens the transaction.
- **What the runner does** (`app/core/migrate.py`):

| Case | What happens |
| --- | --- |
| A migration fails | It leaves no change and no record. The ones before it stay |
| Two runs at once | The second waits for the first (a database lock) |
| A file changed after it was applied | It stops, names the file and applies nothing. A changed comment counts too |
| Two files with one number, or a badly named file | It stops, names them and applies nothing |
| The database has a number with no file (older code) | It prints a warning and goes on |
| Creating the users fails | The migrations stay. Fix the setting and run it again |

- **No migration tool:** plain SQL files and psycopg are enough for one database and one developer. What we give up: no automatic way back, so the owner makes a [backup](../../README.md#update-the-database) first.
- **Tested:** `tests/core/test_migrate.py` compares the real tables of an old and a fresh database.

`schema_migrations`: one row per applied migration.

| Column | Type | Rules |
| --- | --- | --- |
| `number` | `INTEGER` | Primary key. The number in the file's name. |
| `fingerprint` | `TEXT` | Not null. SHA-256 of the file. |
| `applied_at` | `TIMESTAMPTZ` | Not null, default `now()`. |

## Database roles

| Role | Where it comes from | What it can do | Used by |
| --- | --- | --- | --- |
| `injury` | `POSTGRES_USER` in `docker-compose.yml`, a superuser | Everything. Owns the tables. | `setup_db` and the benchmark's role setup (`ADMIN_DATABASE_URL`). Also the AI service, until `ADMIN_DATABASE_URL` is set. |
| `injury_writer` | `DATABASE_URL`, made by `setup_db` when `ADMIN_DATABASE_URL` is set | Log in; `SELECT`, `INSERT`, `UPDATE`, `DELETE` on the nine tables; use their sequences. Nothing else. | The AI service for every read and write. |
| `injury_reader` | `READER_DATABASE_URL`, made by `setup_db` | Log in, and `SELECT` on the `journal` view, which shows the user set for the query. Nothing else. | The agent's SQL tool (`askDatabase`). |
| `redesign_eval` | Made by `app/redesign/compare.py`, `NOLOGIN` | Reads one temporary copy of one user's rows. | The re-architecture benchmark, for the model's untrusted SQL. |

**`injury_reader` in detail**

- Created `LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE`, with `default_transaction_read_only = on` and `statement_timeout = '5s'`.
- `track_activities = off`: every user's query runs as this one role, and Postgres would show each of them the text of the others' running queries.
- `REVOKE ALL` on every table in `public`, then `GRANT SELECT ON journal`.
- `setup_db` then checks what the role can really reach, through role membership or `PUBLIC` too, and stops with an error if it can reach anything but the view.
- It cannot be the same user as `DATABASE_URL`, and it cannot be a superuser.
- It cannot run `set_config`, `pg_terminate_backend`, `pg_cancel_backend` or any function that takes an advisory lock. `setup_db` stops if any user but the admin can (`ADMIN_ONLY_FUNCTIONS`), and prints the command that fixes it.

**`injury_writer` in detail** (built in `setup_writer`, `app/ask_notes/setup_db.py`)

- Two connection URLs. `ADMIN_DATABASE_URL` is the database owner (`injury`): only `setup_db` and the benchmark's role setup use it (`connect(admin=True)`). `DATABASE_URL` is the writer: the service uses it for everything else.
- Created `LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE`. `REVOKE ALL` on every table and sequence in `public`, then `SELECT`, `INSERT`, `UPDATE` and `DELETE` on `notes`, `chunks`, `documents`, `query_log`, `memory_facts`, `write_requests`, `users`, `sessions`, `login_links`, `deleted_users` and `proposals` (the `WRITER_TABLES` list), only `SELECT` and `INSERT` on `audit_log`, and `USAGE` on the sequences. No `CREATE`, no `ALTER`, no `DROP`, no `TRUNCATE`. The owner keeps the tables, so the writer can't change them.
- It has no right on `schema_migrations`.
- It may run one advisory lock function, `pg_advisory_xact_lock(bigint)`: a PDF upload or delete holds it, so two of them never touch the same file at once.
- `setup_db` then checks what the role can really do, through role membership or `PUBLIC` too, and stops with an error if it owns a table, can truncate, can create a schema or an object anywhere, or belongs to any other role. A role it can `SET ROLE` to counts, even with `INHERIT FALSE`, because it lends that role's rights (owning a table, making roles).
- It cannot be the admin, the reader or a superuser, and `DATABASE_URL` must name the same database as `ADMIN_DATABASE_URL`.
- **Why:** a bug or an injection in the service can then change rows but never the schema or the roles.
- **Opt in.** With `ADMIN_DATABASE_URL` unset, `setup_db` makes no writer and `DATABASE_URL` does both jobs, as before, so the service still runs as the superuser. `setup_db` prints a reminder when it is unset.
- A new table (for example `documents`) is added to `WRITER_TABLES`; `setup_db` is run again to grant it.
- **Tested:** `tests/ask_notes/test_writer.py` makes a writer, checks it can insert, update and delete, and that `DROP`, `ALTER`, `CREATE TABLE`, `TRUNCATE`, `CREATE ROLE` and `CREATE TRIGGER` are all refused. The whole Python suite also passes with `DATABASE_URL` set to the writer.

## Planned for Project 4.2

**Planned, not built.** Each block is added by its issue, as a numbered migration (#218). The SQL is the design:
the migration may differ in detail, and its pull request lists each difference.

### Which table holds what, and whose it is

| Table | Holds | Owner column | Issue |
| --- | --- | --- | --- |
| `schema_migrations` | Applied migrations | none | #218, built |
| `users`, `sessions`, `login_links` | Accounts | `users.id`, `user_id` | #219, built |
| `deleted_users` | Ids of deleted accounts | none | #220, built |
| `proposals` | Saves waiting for Confirm | `user_id` | #221, built |
| `audit_log` | Who did what | `user_id`, may be null | #221, built |
| `jobs` | PDF jobs | `user_id` | #222 |
| `chunks.generation`, `documents.active_generation` | Generations | through `documents` | #225 |
| `query_steps` | The steps of a question or job | `user_id` | #229 |
| `worker_reports` | A worker is alive | none | #234 |
| `rate_events` | What counts against a limit | `user_id` or a hashed key | #235 |
| `answer_reports` | A question and answer the user chose to send | `user_id` | #245 |
| `deletions`, `backup_runs` | What was deleted, and backups | none | #236 |
| OAuth clients, codes, tokens | Remote MCP (optional) | `user_id` | #243 |

- Deleting an account removes every row with its `user_id`. A test finds every table with that column.
- Notes, documents, facts and logs have **no foreign key** to `users`: tests and evals use made-up users.

### Proposals and the audit log

```sql
CREATE TABLE proposals (
    user_id         TEXT NOT NULL,
    key             UUID NOT NULL,                    -- the idempotency key on the card
    conversation_id UUID NOT NULL,
    tool            TEXT NOT NULL,
    args            JSONB NOT NULL,
    question        TEXT,                             -- cleared when the user deletes a note, PDF or fact
    running_since   TIMESTAMPTZ,
    expires_at      TIMESTAMPTZ NOT NULL,             -- 24 hours
    PRIMARY KEY (user_id, key)
);
CREATE TABLE audit_log (
    id         BIGSERIAL PRIMARY KEY,
    at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    user_id    TEXT,                                  -- null: unknown email, account deleted
    action     TEXT NOT NULL,
    thing_id   TEXT,
    result     TEXT NOT NULL,
    request_id UUID NOT NULL
);
CREATE INDEX ON audit_log (user_id, at);
CREATE INDEX ON audit_log (at);
```

`proposals` is built (`007_proposals.sql`). Beyond the SQL above it has the `refuse_deleted_user` trigger, so a run that is still going when an account is deleted stores nothing. `args` and `question` hold health text, so the row is deleted when the save is done or cancelled, or after 24 hours: expired rows go when the service starts and when a new proposal is saved. Deleting a note, PDF or fact clears `question` in the same transaction. `running_since` marks a Confirm at work, so a Cancel at the same moment does not say "Not saved."

`audit_log` is built (`008_audit_log.sql`), with the same trigger. It never holds text from a note, a question, a file
name or an email. The app's users may only add and read. Two `SECURITY DEFINER` functions are the only deletes, and only
the writer may run them: `delete_audit_of` (a deleted account's rows; it refuses while the account exists) and
`delete_old_audit` (rows older than 1 year, when the service starts).

- **Append-only holds only when the service runs as the writer** (`ADMIN_DATABASE_URL` set). Without it the service is the owner and could change any row.
- **Actions:** `login`, `login_failed`, `logout`, `password_reset`, `invite_used`, `note_saved`, `pdf_saved`, `fields_corrected`, `note_deleted`, `pdf_deleted`, `fact_saved`, `fact_deleted`, `proposal_confirmed`, `proposal_cancelled`, `pdf_opened` (also a download), `account_deleted`, `owner_invite`, `owner_reset`, `owner_end_sessions`, `owner_move_data`.
- A change and its row are one transaction (`app/core/audit.py`): no row, no change. A PDF whose opening can't be recorded is not opened.
- A Cancel pressed while a Confirm is saving removes the card first, so that Confirm records its row on its own, after the save.
- A change to a saved row locks the user's `users` row first, as an account delete does, so the two can't deadlock.
- `account_deleted` and a failed log in with an unknown email have no user. Reads of single notes and lists are not recorded.
- `move-data` does not move audit rows: they say who did it at the time.
- `request_id` is the query log's id where there is one, else one random id for each request.
- The owner reads it with `app.core.audit_report`, 50 rows at a time. Its dates and times are in the computer's timezone.

### Jobs and generations

```sql
CREATE TABLE jobs (
    id            BIGSERIAL PRIMARY KEY,
    user_id       TEXT NOT NULL,
    kind          TEXT NOT NULL DEFAULT 'upload' CHECK (kind IN ('upload', 'reread')),
    file_hash     TEXT NOT NULL,
    original_name TEXT NOT NULL,
    state         TEXT NOT NULL CHECK (state IN ('uploading', 'waiting', 'running', 'done', 'failed', 'dead')),
    code          TEXT,                               -- the refusal code, never text from the PDF
    document_id   BIGINT REFERENCES documents (id) ON DELETE CASCADE,
    chunk_count   INTEGER,
    blank_pages   INTEGER[],
    hidden_pages  INTEGER[],                          -- #280: warn, do not refuse
    tries         SMALLINT NOT NULL DEFAULT 0 CHECK (tries BETWEEN 0 AND 4),
    next_try_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    lease_until   TIMESTAMPTZ,
    token         BIGINT NOT NULL DEFAULT 0,          -- raised on every take
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at   TIMESTAMPTZ
);
CREATE UNIQUE INDEX jobs_one_unfinished ON jobs (user_id, file_hash)
    WHERE state IN ('uploading', 'waiting', 'running');
CREATE INDEX ON jobs (state, next_try_at);
CREATE INDEX ON jobs (user_id, created_at);

ALTER TABLE chunks ADD COLUMN generation INTEGER NOT NULL DEFAULT 1;
ALTER TABLE documents ADD COLUMN active_generation INTEGER NOT NULL DEFAULT 1;
-- the unique rule on document chunks becomes (document_id, generation, position, embed_model)
```

| State | Means | Leaves it when | Attempts and lease |
| --- | --- | --- | --- |
| `uploading` | Recorded, file not yet written | The file is written, or removed after 1 hour | none |
| `waiting` | Ready from `next_try_at` | A worker takes it | |
| `running` | A worker holds it | Done, refused, failed, or the lease ends | Lease 2 min, renewed every 30 s. Each take adds 1 to `tries` and `token` |
| `done` | Saved | Removed after 24 hours | |
| `failed` | Refused for good | Removed after 24 hours | |
| `dead` | 4 tries used, or a missing model | Owner restarts it, a new upload, or 30 days | A restart sets `tries` to 0 and keeps `token` |

The database's clock decides every time.

### Traces, limits, backups

```sql
CREATE TABLE query_steps (
    request_id    UUID NOT NULL,
    seq           INTEGER NOT NULL,
    user_id       TEXT NOT NULL,
    name          TEXT NOT NULL,                      -- from a fixed list
    started_at    TIMESTAMPTZ NOT NULL,
    ms            INTEGER NOT NULL,
    ended         TEXT NOT NULL,
    input_tokens  INTEGER,
    output_tokens INTEGER,
    chunk_ids     BIGINT[],
    scores        REAL[],
    PRIMARY KEY (request_id, seq)
);
ALTER TABLE query_log ADD COLUMN first_word_ms INTEGER, ADD COLUMN question_chars INTEGER,
    ADD COLUMN answer_chars INTEGER, ADD COLUMN bad_answer TEXT CHECK (bad_answer IN ('empty', 'malformed')),
    ADD COLUMN fingerprint TEXT;                      -- HMAC of user id and question
-- query_log.outcome gets 'stopped'
CREATE TABLE worker_reports (worker_id TEXT PRIMARY KEY, seen_at TIMESTAMPTZ NOT NULL);
CREATE TABLE rate_events (
    id BIGSERIAL PRIMARY KEY, user_id TEXT, key_hmac TEXT, kind TEXT NOT NULL,
    at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK ((user_id IS NULL) <> (key_hmac IS NULL))
);
CREATE INDEX ON rate_events (user_id, kind, at);
CREATE INDEX ON rate_events (key_hmac, kind, at);
CREATE TABLE deletions (id BIGSERIAL PRIMARY KEY, kind TEXT NOT NULL, thing_id TEXT NOT NULL,
                        at TIMESTAMPTZ NOT NULL DEFAULT now());   -- no user_id column, on purpose
CREATE TABLE backup_runs (id BIGSERIAL PRIMARY KEY, file TEXT NOT NULL, sha256 TEXT NOT NULL,
                          checked_at TIMESTAMPTZ NOT NULL);
```

**Deletions outlive the database:** the backup program copies new `deletions` lines to a small file next to the
backups every minute (#236). Restore deletes again only the lines made after the chosen backup's database snapshot,
and refuses a damaged file. Older lines are skipped: a restored database hands out the same ids again, so an old line
could delete a new row. A line is removed only when no backup older than it exists.

**What a trace never stores:** the question, a prompt, the answer, a quote, note or PDF text, a file name, a tool's
arguments. Traces and the query log are deleted after 30 days, except eval rows.

### Reports of a wrong answer

```sql
CREATE TABLE answer_reports (
    id         BIGSERIAL PRIMARY KEY,
    user_id    TEXT NOT NULL,
    question   TEXT,                                  -- the user may remove either part
    answer     TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (question IS NOT NULL OR answer IS NOT NULL)
);
CREATE INDEX ON answer_reports (user_id);
CREATE INDEX ON answer_reports (created_at);
```

The writer adds a row and deletes an account's rows, but cannot read the text. The worker deletes rows older than 30
days. Only the admin reads them. A backup holds them until it is deleted, after 30 days (#236).

### Database users

| User | Setting | May | Issue |
| --- | --- | --- | --- |
| `injury` (admin) | `ADMIN_DATABASE_URL` | Everything. Migrations and setup only | built |
| `injury_writer` | `DATABASE_URL` | Read and change the app's rows; audit log: add and read only; `answer_reports`: add, delete, read `user_id` only; read `schema_migrations`, from #234 | #218 to #236 |
| `injury_reader` | `READER_DATABASE_URL` | Read the `journal` view of the user set for the query | built |
| `injury_worker` | `WORKER_DATABASE_URL` | Jobs: read, change, delete. Documents, chunks, steps: read and add. From #225 also: switch the active generation, delete old chunks. Audit: add, and read `at` and `action`, for the alerts. Worker reports: all. `answer_reports`: delete old rows, read `created_at` only. Query log and steps: also read, for the alerts, and delete old rows. `backup_runs`: read, for the late-backup alert | #222, #225, #229, #230, #234, #236, #245 |
| `injury_backup` | `BACKUP_DATABASE_URL` | Read every table and every sequence, run `set_config`. Write backup records only | #236 |

- A right on a table does not cover its id sequence. A user that adds rows also needs `USAGE` on that table's sequence.
- The backup rights were tried on an empty Postgres 17 with all these tables: `pg_dump` as `injury_backup`, then a restore, both worked. Without the sequences or `set_config`, `pg_dump` stops.
- The `journal` view is `WHERE user_id = current_setting('app.user_id', true)`: with no user set it shows nothing.
- `EXECUTE` on `set_config` is taken from `PUBLIC`, so the model's SQL cannot change that setting. Only the admin has it now. `injury_backup` needs it too, because `pg_dump` calls it when it connects: #236 adds that user to the check in `setup_db`, which today allows only the admin.

### Moving the owner's data from `demo`

1. The owner stops the app, so nothing new is written, and backs up the database.
2. Runs the migrations, makes an invite, accepts it: the owner now has a user id.
3. Runs the move command (#220): every table with a `user_id` goes from `demo` to that id, in one transaction. It prints counts only.
4. PDF files are named by their hash, so no file moves.
5. Before writing anything new, the owner logs in and checks that the notes, documents and facts are there, and that the counts match.
6. If they are not: restore the backup and start the old version again. Nothing is lost, because nothing was written since the backup.
