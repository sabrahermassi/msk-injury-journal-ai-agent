# Query log

|                  |                                                                                    |
| ---------------- | ---------------------------------------------------------------------------------- |
| **Table**        | `query_log` in the same Postgres (`app/core/migrations/`)                          |
| **Code**         | `app/core/query_log.py` (the trace), `app/core/query_log_report.py` (the summary)  |
| **What it does** | One row per question: ids, scores, outcome, tokens and timings                     |
| **Why**          | Every eval and every real question has numbers from day one, not as an afterthought |

## What one row holds

| Column                       | Example                     | Meaning                                                          |
| ---------------------------- | --------------------------- | ---------------------------------------------------------------- |
| `request_id`                 | `3f2c…`                     | Unique id, also sent back in the `X-Request-ID` header           |
| `feature`                    | `agent`                     | Which AI feature: `agent` (P4, every agent question), `eval` (the harness), `summary` (the doctor summary highlights). `search` (P1) and `ask_notes` (P2) rows came from `/search` and `/ask`, removed in Project 4.1 |
| `scope`                      | `in_scope`                  | The input check's label: `in_scope`, `out_of_scope`, `urgent` (a crisis: no search, no answer) |
| `chunk_ids`, `scores`        | `{12,7,31}`, `{0.81,0.7,…}` | Retrieved chunks, best first, and their scores. For `summary`: the ids of the notes read, with no scores |
| `dropped_by_threshold`       | `2`                         | How many chunks a score cutoff removed (0.65 before Project 4.1, none then, the MiniLM rerank cutoff since) |
| `quote_check`                | `retried`                   | `passed` first time, `retried` (passed the second time), `failed` |
| `outcome`                    | `answered`                  | `answered`, `refused` (a failed answer check, a quote check that failed twice (it includes the answer's numbers, dates, sides and doctors), an answer that gave medical advice twice, or the off-topic reply, from the model or from code: its `scope` is then `out_of_scope`), `not_found` (also an agent turn whose askNotes found nothing: the run keeps this label instead of overwriting it with `answered`), `error`, `timeout`, `needs_confirmation` (waiting for Run, Remember or Save), `needs_clarification` (waiting for the answer to a clarifying question). Never empty for an agent question since Project 4.1 |
| `input_tokens`, `output_tokens` | `912`, `64`              | Ollama's `prompt_eval_count` and `eval_count`, summed over the request |
| `retrieval_ms`, `generation_ms`, `total_ms` | `40`, `2300`, `3100` | Time spent searching, time the model spent writing, and the whole request |
| `run_id`, `case_id`, `search_mode`, `k`, `hit`, `recall`, `reciprocal_rank` | | Eval rows only (from step 3). Empty for real questions |
| `faithful`, `answer_relevant` | `true`, `false` | The judge's verdict on a generated answer (from step 10). Eval rows only |

With a local model, tokens and time are the cost. With a cloud model, cost = tokens × the price per token.
The row doesn't count model calls. The agent's model calls per question are in the trace's `done` event only, so a run that ends with an `error` event (a model call failed after an earlier one worked) has no count anywhere.

## Never logged

- No note text, question text, quotes, answers or personal data. **IDs and numbers only.**
- A test (`test_a_row_holds_ids_and_numbers_only`) fails if a new field is typed as text (`str`), whatever its default. Labels like `scope` and `outcome` are limited to fixed values.

## How it works

```mermaid
flowchart LR
    E["Endpoint"]
    T["Start trace"]
    R["Retrieve"]
    M["Model calls"]
    Q["Quote check"]
    S["Save row"]

    E --> T
    T --> R
    R --> M
    M --> Q
    Q --> S
```

- **Start trace**: `/agent/stream` starts a trace (before Project 4.1, `/ask` and `/ask/stream` did). It lives in a context variable, so deeper code can add to it without passing it through every function.
- **Retrieve**: adds the chunk ids, scores, the number the threshold dropped, and the retrieval time.
- **Model calls**: every Ollama call adds its token counts; answer calls add their time.
- **Quote check**: adds `passed`, `retried` or `failed`, and the outcome.
- **Save row**: written at the end. The write is wrapped: if Postgres is down, the answer still goes out and a warning is logged.

Outside an endpoint (tests, scripts, experiments) there is no trace, and the same helpers do nothing.

## Where it lives

| Choice                       | Instead of     | Why                                                                                   |
| ---------------------------- | -------------- | ------------------------------------------------------------------------------------- |
| A Postgres table             | A JSONL file   | No new dependency; evals become a SQL `GROUP BY`; a file needs a parser and rotation  |
| A context variable for the trace | A `trace` argument on every function | Existing functions and tests stay unchanged; the cost is a little "magic" |
| Save at the end, never raise | Save as you go | One write per question; logging can never break an answer                             |

## Per-feature summary

```bash
uv run --env-file .env python -m app.core.query_log_report --days 7
```

```
feature    requests   avg ms   p95 ms   max ms  tokens  refused  not found  errors
ask_notes        42     3120     6900     9100    1010       5%        12%      2%
```

It shows what each AI feature costs, how slow it is and how often it fails, and catches a prompt or model change that makes things worse. Eval rows are left out.

## How the evals reuse it

The eval harness (step 3) writes one row per golden question with `feature = 'eval'`, a `run_id`, the `case_id` and the `search_mode`. Hit rate, recall, MRR and latency per search mode are then one query:

```sql
SELECT search_mode, avg(hit::int) AS hit_rate, avg(recall) AS recall, avg(reciprocal_rank) AS mrr,
       avg(retrieval_ms) AS avg_ms
FROM query_log WHERE run_id = '...' GROUP BY search_mode;
```

Project 5's tracing extends this table instead of starting from zero.

## Agent questions

Since Project 4.1, each agent question writes one row with `feature = 'agent'`, and its id comes back in `X-Request-ID`. askNotes fills `scope`, `chunk_ids`, `scores` and `quote_check` on that row (if it runs twice in one question, the last call wins), and every model call adds its tokens. The `outcome` comes from how the run stopped: `answered`, `refused` (failed the answer check), `timeout`, `error`. When the run stopped to ask the user, it is `needs_confirmation` (a save or a query to confirm) or `needs_clarification` (a clarifying question). Clicking Confirm writes no row.

## Not covered yet

- The Journal (`/journal`) runs no language model and writes no row, except for the doctor summary highlights, which use a model and write a `summary` row. (`search` stays an allowed feature value for Project 1's old rows.)
- The TS API doesn't forward `X-Request-ID` yet; the Python service sends it.
