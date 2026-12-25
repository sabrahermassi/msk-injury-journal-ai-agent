# Text-to-SQL: askDatabase (Project 4, step 9)

|                  |                                                                                         |
| ---------------- | --------------------------------------------------------------------------------------- |
| **Tool**         | `askDatabase` in `app/agent/tools.py`, checks and runs in `app/agent/database.py` |
| **Reads**        | the `journal` view only (`app/core/migrations/`): the notes of the user who asks     |
| **Runs as**      | a read-only Postgres user, `READER_DATABASE_URL` in `.env`, made by `setup_db`          |
| **What it does** | Questions over all notes: how many, average, most often, first or last date              |
| **Why**          | searchNotes returns 5 notes and askNotes reads a few chunks: neither can count 40 notes |

## How it works

The model writes one SELECT as the tool's argument, with a confidence, `high` or `low`. The table
layout is in the tool description: column names and types, never note text.

```
askDatabase {"sql": "SELECT count(*) FROM journal WHERE body_part = 'knee'", "confidence": "high"}
→ SQL: SELECT count(*) FROM journal WHERE body_part = 'knee'
  1 row:
  count
  23
```

## The layers: code decides, not the model

| # | Layer | Stops |
| - | ----- | ----- |
| 1 | **Clean**: one statement, no comments, starts with SELECT or WITH | `DELETE …`, `SELECT 1; DROP TABLE notes`, `SELECT 1 -- …` |
| 2 | **Wrap**: `SELECT * FROM (<query>) AS q LIMIT 101` | a write inside a `WITH`; returning more than 100 rows |
| 3 | **Postgres parses it**: `EXPLAIN` plans it without running it; the plan may read only `notes` (through the view) and change nothing | `SELECT rolname FROM pg_roles`, a subquery on `memory_facts` |
| 4 | **Read-only user**: it can read the `journal` view and nothing else; read-only transactions; 5 s limit | `SELECT * FROM notes`, `set_config('role', 'injury', …)`, `pg_sleep(…)`, and any write even with layers 1–3 gone |
| 5 | **Confirm when unsure**: with `confidence: low` the database checks the query first, then the agent stops and asks (a query it can't run goes back to the model). The web page asks in plain words, with the SQL under "Show the query"; the terminal shows the SQL. **Confirm** runs it, **Cancel** says "Not run." | a guessed query on a vague question |
| 6 | **Show the SQL** with the rows | a wrong filter you can see (`'knees'` instead of `'knee'`) |
| 7 | **Bounded result**: Postgres cuts every value to 201 characters before sending it; at most 20 columns, 100 rows | `SELECT repeat('x', 10000000) …` filling the service's memory |
| 8 | **Safe errors**: a database error goes back as a fixed reason (`type error`, `took too long`, `not allowed`), never Postgres's message. Only a misspelled column or table, or a syntax error, keeps its message, since it quotes the SQL, not the data | `SELECT text::int FROM journal`, whose Postgres error would quote a note |
| 9 | **One user per query**: our code sets the user for the transaction, and the view shows only their notes. No user set: no rows. The reader may not run `set_config`, the one function that could change the user. Postgres does not publish the text of the reader's running queries, and the reader may not stop a session or take an advisory lock | a query that names another user, also inside a subquery or `query_to_xml`; reading or stopping another user's query while it runs; filling the lock table so nobody can connect |

Code drops an `ORDER BY` from a query that returns one max, count or average, because Postgres refuses it.

`setup_db` also checks what the reader can really reach, including access through a role it belongs to
or through PUBLIC, and stops if it can read anything but the journal view, or if anyone but the admin can run `set_config`, stop a session or take an advisory lock (the writer may take the one a PDF upload needs). A confirmed query that is
refused says why ("Not run: unknown column …") instead of "Saving failed", and isn't retried.

Layer 3 uses Postgres's own parser, the one that would run the query, instead of a Python SQL parser:
no new dependency, and nothing differs between what is checked and what runs.

When a query finds no rows, the result lists the `body_part` values that exist, so the model can fix a
guess like `'knees'` and try again. The model sees that hint; you never do.

After you press Run, the page shows a plain sentence written by code from the rows (`plain_answer`):
"4 notes about knee." for a `count(*)`, "No notes about seizure." when nothing matches (the words come from
the query's `ILIKE '%…%'`), "Last date: 2026-04-02" for one value, one line per row otherwise. A topic is
named only when the whole `WHERE` is `ILIKE '%word%'` checks joined by `OR`: with a `NOT`, an `AND` or
another condition, the page says "Nothing in your journal matches." or "2 notes match." instead. The SQL and
the rows are folded under it.

Layer 5 is the weakest: a 3B model rating its own confidence is not reliable. Layers 1 to 4 are the
safety; layer 5 only saves you from running a query you didn't mean.

## Setup

Add to `.env`, with your own password (`setup_db` creates the user with it):

```
READER_DATABASE_URL=postgresql://injury_reader:<your password>@localhost:5432/injury_ai
```

Then `uv run --env-file .env python -m app.ask_notes.setup_db`. The tests in `tests/agent/test_database.py`
and `tests/test_user_id.py` (layer 9) check every row of the table above against a real Postgres, with made-up notes only.
