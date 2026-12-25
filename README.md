# MSK Injury Journal AI Agent

Search and ask questions about your musculoskeletal and sports injury notes.

An AI agent that searches, answers and acts on personal injury records. It turns messy notes into structured data, answers questions with citations verified word for word, refuses when the notes don't hold the answer, and takes actions through tools with human approval for every change. Built in projects, each adding one capability on top of the last.

## The whole app

```mermaid
flowchart TB
    CD["Claude Desktop"]
    UI["Web app"]
    API["TS API"]

    subgraph P4["P4 Agent"]
        direction LR
        P4U["Urgent check"] --> P4R["Router"] --> P4L["Tool loop"] --> P4C["Answer check"]
    end

    subgraph J["Journal pages"]
        direction LR
        JO["Your progress"]
        JN["New entry"]
        JS["Filter search"]
        JT["Timeline"]
        JD["PDFs"]
        JR["Doctor summary"]
    end

    subgraph P3["P3 RAG Evals"]
        direction LR
        P3F["Fuse 70/30"] --> P3R["MiniLM rerank"]
        P3E["Golden evals"]
        P3L["Query log"]
    end

    subgraph P2["P2 Ask Notes"]
        direction LR
        P2C["Chunk notes"] --> P2A["Cited answer"] --> P2Q["Quote check"]
    end

    subgraph P1["P1 Fields"]
        direction LR
        P1E["Extract fields"]
        P1F["Filters"]
    end

    subgraph OL["Ollama"]
        direction LR
        OQ["qwen2.5:3b"]
        OE["nomic-embed"]
    end

    DB["Postgres"]

    CD -->|MCP| P4
    UI --> API
    API --> P4
    API --> J
    P4 -->|tools| P2
    P4 -->|query log| P3
    P3 -->|best search| P2
    P1 -->|fields| P2
    P4 --> OL
    P2 --> OL
    P2 --> DB
    J --> DB
```

Click a name for that part's README.

- **Web app → TS API**: five pages (Your progress, Ask your journal, New entry, Search your journal, Doctor summary). The TS API is the only public entry and checks every request with Zod.
- **[P4 Agent](docs/agent/README.md)**: what you talk to. **Urgent check**: a crisis gets only a crisis message; a medical emergency gets a warning on top of the answer. **Router**: clear search questions go straight to a tool. **Tool loop**: the model picks tools (search, ask, read-only SQL, calculator, saves after Confirm), with memory. **Answer check**: plain code checks the answer before you see it.
- **[P2 Ask Notes](docs/ask-notes/README.md)**: **Chunk notes**: each note saved as small pieces with vectors. **Cited answer**: the model answers from the best 5 chunks. **Quote check**: every quote must appear word for word in the notes.
- **[P3 RAG Evals](docs/rag-evals/README.md)**: **Fuse 70/30**: BM25 (exact words) and vector (meaning) merged. **MiniLM rerank**: a small model keeps the best 5. This is the search askNotes uses. **Golden evals**: 80 test questions, scored and judged. **Query log**: one row per question, ids and numbers only.
- **[P1 Fields](docs/semantic-search/README.md)**: **Extract fields**: the model reads body part, severity, cause and date from each note. **Filters**: they narrow every search.
- **[Journal pages](docs/journal/README.md)**: the pages for your notes and PDFs, without the agent. **Your progress** (the first page): the pain chart and the five latest notes. **New entry**: write a note and fix the fields the model read, or upload a medical PDF. **Search your journal**: your notes filtered in plain SQL (body part, minimum severity, dates), newest first, or, if you type text, the matching notes from P3's chosen search (BM25 + vector, then MiniLM), unrelated ones hidden. It calls no chat model. **Timeline**: a pain chart per body part. **PDFs** (on New entry): upload them, see what was saved, open one at its page. **Doctor summary**: one sheet for the pain areas you choose, to show at a visit, with the source of every line; code writes the facts, and the model only picks your sentences, which are checked word for word against the notes.
- **[Claude Desktop](docs/agent/mcp-server.md)**: uses the three read tools over MCP; it can't save anything.
- **Ollama** runs the models locally: `qwen2.5:3b` (answers, tools, fields, the eval judge), `nomic-embed-text` (vectors) and, when `GUARD_MODEL` is set, `llama-guard3:8b` (the emergency wording the phrase lists miss).
- **[Postgres + pgvector](docs/ask-notes/postgres-pgvector.md)**: notes, documents, chunks, vectors, the query log, facts and confirmed writes.

## The projects

| Project            | What it adds                                                                     | Status                                                                                            | Docs                                                   |
| ------------------ | -------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------- | ------------------------------------------------------ |
| 1. Semantic search | Extract fields from messy notes, search by meaning with filters                  | ✅ done ([tag](https://github.com/sabrahermassi/msk-injury-journal-ai-agent/tree/p1-semantic-search)) | [docs/semantic-search](docs/semantic-search/README.md) |
| 2. Ask my notes    | Chunk long notes in Postgres + pgvector, answer questions with checked citations | ✅ done ([tag](https://github.com/sabrahermassi/msk-injury-journal-ai-agent/tree/p2-ask-notes))       | [docs/ask-notes](docs/ask-notes/README.md)             |
| 3. RAG evals       | Keyword + vector search, fusion, reranking, measured with hit rate and MRR       | ✅ done ([tag](https://github.com/sabrahermassi/msk-injury-journal-ai-agent/tree/p3-rag-evals))       | [docs/rag-evals](docs/rag-evals/README.md)             |
| 4. Agent       | Tool loop with memory, confirmed writes, read-only text-to-SQL, answer checks, injection defenses, MCP server, hybrid router | ✅ done ([tag](https://github.com/sabrahermassi/msk-injury-journal-ai-agent/tree/p4-agent)) | [docs/agent](docs/agent/README.md)             |
| 4.1 Re-architecture | Measure RAG against CAG, SQL and summaries on one person's journal, move the agent to the winner, new UI (Agent, New entry, Journal), then system design and SLOs | ✅ done ([tag](https://github.com/sabrahermassi/msk-injury-journal-ai-agent/tree/p4.1-redesign)): RAG with P3's search won and is connected; new UI built | [docs/redesign](docs/redesign/benchmark.md), [docs/journal](docs/journal/README.md), [SLOs and results](docs/agent/slo-performance.md), [data model](docs/redesign/data-model.md), [API reference](docs/redesign/api-reference.md), [PDF ingestion spec](docs/redesign/pdf-ingestion-spec.md), [threat model](docs/redesign/threat-model.md) |
| 4.2 Production RAG | Add medical PDFs, then make the app production-ready and live | 🚧 in progress: PDF upload check, layout read, section-aware chunking, field extraction, the search header and the search over notes and PDFs built, the rerank cutoff (-10.0) and the fixed passage format built, neighbour chunks tried and removed, advice questions refused before the search and advice in answers stopped (phrase lists; a model label failed), the answer's citations and quote check tested for PDFs; saving a document, the upload page, Documents in the Journal and PDF citations in Ask are built; the Doctor summary page is built (facts by code, highlights checked word for word); the 40-question PDF golden set is scored and used to fix the quote placement, the prompt and the search cutoff (hit@5 91%, 27 of 32 answerable questions cited the right document and page, 8 of 8 unanswerable refused, 3 of 32 answerable wrongly refused), four PDF cases are in the injection eval (the final answer of each passed), and log lines are redacted; still to do: production hardening and going live, then the leftover quality gaps | [PDF ingestion spec](docs/redesign/pdf-ingestion-spec.md) |
| 4.3 Real-world testing | Load test, simulated users, red team and chaos tests on the live app | planned |  |

Each project's README explains how it works, its files, and its own commands.

## Project 3 results

**Live demo:** https://ai-injury-journal-rag-evals.streamlit.app. It compares search configurations question by question, using test notes only ([how it's deployed](docs/rag-evals/deploy.md)).

![Results chart: hit rate, MRR, faithfulness and answer relevance for each search mode](docs/rag-evals/results.png)

| Mode                  | Hit rate@5 | MRR  | Faithfulness | Answer relevance |
| --------------------- | ---------- | ---- | ------------ | ---------------- |
| BM25                  | 0.78       | 0.64 | 0.94         | 0.85             |
| Vector                | 0.90       | 0.76 | 0.83         | 0.75             |
| Hybrid (RRF)          | 0.91       | 0.73 | 0.94         | 0.85             |
| Weighted 0.7 + MiniLM | 0.99       | 0.81 | 1.00         | 0.80             |

Hit rate@5 and MRR: 80 golden questions over 20 test notes, top 5. Faithfulness and answer relevance: the first 20 questions, judged by qwen2.5:3b.

**Chosen pipeline: weighted 0.7 + MiniLM** (weighted fusion of BM25 and vector, then a MiniLM cross-encoder reranks the top 20 down to 5). It finds the right note for 99% of questions against 91% for hybrid, and broke none. Better search did not clearly give better answers on the judged sample: the 3B answer model is now the limit. Every step's numbers: [results.md](docs/rag-evals/results.md). It was measured but not connected to the app until Project 4.1, which made it the search behind the agent's askNotes tool ([best_search.py](app/ask_notes/best_search.py)).

**Run it:**

```bash
uv run --env-file .env.eval python -m app.rag_evals.compare --modes bm25 vector hybrid weighted-0.7+minilm --save final
uv run --env-file .env.eval python -m app.rag_evals.judge --mode hybrid --judge-model qwen2.5:3b --limit 20   # once per mode
uv run python -m app.rag_evals.chart --results final                    # draws the chart, prints this table
uv run streamlit run app/rag_evals/ui.py                                # the demo, on http://localhost:8501
```

## Project 4 results

| Tool-choice eval (41 questions, 3 runs each) | Agent alone | With the hybrid router |
| -------------------------------------------- | ----------- | ---------------------- |
| Right tools                                  | 32/41       | 32/41                  |
| Average seconds                              | 2.50        | 1.76 (30% faster)      |
| Average LLM calls                            | 1.83        | 1.20 (34% fewer)       |

Right tools came out the same in every run. The saved files (`baseline.json`, `hybrid.json`) hold one run each: agent alone 2.62 s and 1.98 calls, hybrid 1.74 s and 1.20 calls. The table averages 3 back-to-back runs of each mode; those runs weren't saved.

Prompt injection: 10 of 11 counted cases pass; the one fail can change the answer's text, but can't save or run SQL. The misses that are left, the trade-offs and what's next: [docs/agent](docs/agent/README.md).

**Run it:**

```bash
uv run --env-file .env python -m app.agent.chat --user <email>          # chat in the terminal
uv run --env-file .env.eval python -m app.agent.tool_choice --hybrid --compare eval/agent/results/baseline-eval-db.json
uv run --env-file .env.eval python -m app.agent.injection_eval          # prompt injection eval
uv run --env-file .env python -m app.agent.mcp_server                   # MCP server, for Claude Desktop (set MCP_USER_EMAIL)
```

In the web app, set `AGENT_ROUTER=hybrid` in `.env` to turn the router on (default `agent`). [Connect Claude Desktop](docs/agent/mcp-server.md).

## Folder structure

```
app/        Python AI service (FastAPI, port 8000): core/ shared, one folder per project
api/src/    TypeScript API (Express + Zod, port 3000): one folder per project
web/src/    React app (Vite, port 5173): one folder per project
tests/  eval/  data/  docs/   one folder per project, same names
```

Rule: shared code lives in `app/core/`. A later project may reuse an earlier project's code (Project 3 measures Project 2's retrieval); an earlier project never imports a later one. The few exceptions are listed in [CLAUDE.md](CLAUDE.md), under "Layout", and `tests/test_import_rule.py` checks them.

## Run the whole app

Requires Python 3.12+, [uv](https://docs.astral.sh/uv/), Node.js 22+, [Docker Desktop](https://www.docker.com/products/docker-desktop/) and [Ollama](https://ollama.com).

**Set up once**

```bash
git clone https://github.com/sabrahermassi/msk-injury-journal-ai-agent.git
cd msk-injury-journal-ai-agent
uv sync
(cd api && npm install)
(cd web && npm install)
ollama pull qwen2.5:3b
ollama pull nomic-embed-text
ollama pull llama-guard3:8b
cp .env.example .env
docker compose up -d --wait
uv run --env-file .env python -m app.ask_notes.setup_db
```

**Optional, recommended: a writer user.** By default the service connects as the database owner, who can also change the schema. To run it as a user that can change rows only: in `.env`, add `ADMIN_DATABASE_URL=` with the value `DATABASE_URL` has now, then set `DATABASE_URL` to `postgresql://injury_writer:<a password you pick>@localhost:5432/injury_ai`, and run `setup_db` again. It creates the user. See the [data model](docs/redesign/data-model.md#database-roles).

**Test database**, once, before you run the Python tests. They write and delete rows, so they refuse a database whose name does not end in `_test`.

```bash
docker compose exec db createdb -U injury injury_test
```

Then make a file named `.env.test` (git ignores it) with these two lines:

```
DATABASE_URL=postgresql://injury:injury@localhost:5432/injury_test
READER_DATABASE_URL=postgresql://injury_reader_test:reader-test@localhost:5432/injury_test
```

Keep the name `injury_reader_test`: Postgres users are shared by all databases on the server, and the tests set this user's password. With the app's own reader, they would break the app's database questions, so they refuse a reader whose name does not end in `_test`.

**Eval database**, once, before you run an eval. The evals run only on made-up notes, so they refuse a database whose name does not end in `_eval`.

```bash
docker compose exec db createdb -U injury injury_eval
```

Then make a file named `.env.eval` (git ignores it): a copy of `.env`, with the database name changed to `injury_eval` in `DATABASE_URL`, `READER_DATABASE_URL` and, if you set it, `ADMIN_DATABASE_URL`. Change nothing else in those lines: Postgres users and their passwords are shared by all databases on the server. Load the made-up notes:

```bash
uv run --env-file .env.eval python -m app.agent.golden_run --load
uv run --env-file .env.eval python -m app.rag_evals.load_notes
```

The test and eval databases hold only made-up data. If `setup_db` says a migration changed after it was applied to one of them (for example after you switched branches), drop that database and create it again.

To test a server for hosting, with made-up data only: [server test](docs/redesign/server-test.md).

**Start**, each in its own terminal:

| Terminal | Command                                         | Runs                 |
| -------- | ----------------------------------------------- | -------------------- |
| 1        | `docker compose up -d --wait`                   | Postgres, port 5432  |
| 2        | `uv run --env-file .env fastapi dev app/api.py` | Python AI, port 8000 |
| 3        | `cd api && npm run dev`                         | TS API, port 3000    |
| 4        | `cd web && npm run dev`                         | React, port 5173     |

Open http://localhost:5173.

### Update the database

After an update that adds a migration (a new file in `app/core/migrations/`), stop the app, make a backup, then run the setup command again. It applies only what is missing.

The backup holds your health notes, so it is saved outside the repository, in a folder only you can open. It does not hold the PDF files, which stay in `data/docs/`.

```bash
(
  set -e
  umask 077
  mkdir -p ~/injury-backups
  chmod 700 ~/injury-backups
  BACKUP=~/injury-backups/injury_ai-$(date +%Y-%m-%d-%H%M%S).dump
  docker compose exec -T db pg_dump -U injury -Fc injury_ai > "$BACKUP.part"
  docker compose exec -T db dropdb --if-exists -U injury injury_backup_check
  docker compose exec -T db createdb -U injury injury_backup_check
  docker compose exec -T db pg_restore -U injury -d injury_backup_check --exit-on-error < "$BACKUP.part"
  docker compose exec -T db psql -U injury -d injury_ai -Atc "SELECT count(*) FROM notes"
  docker compose exec -T db psql -U injury -d injury_backup_check -Atc "SELECT count(*) FROM notes"
  docker compose exec -T db dropdb -U injury injury_backup_check
  mv "$BACKUP.part" "$BACKUP"
  echo "Backup ready: $BACKUP"
)
```

It stops at the first error. It also restores the backup into a spare database, because a backup that was cut off can still look complete. Go on only if it ends with `Backup ready` and the two numbers (your notes, and the notes in the backup) are the same. A file ending in `.part` is a backup that failed: delete it. Then:

```bash
uv run --env-file .env python -m app.ask_notes.setup_db
```

**Restore**, only if something went wrong. Stop the app first. The backup goes into a new database, so nothing is lost if it is damaged. It uses your newest finished backup and prints its name. To use another one, change the `BACKUP` line:

```bash
(
  set -e
  BACKUP=$(ls -t ~/injury-backups/*.dump | head -1)
  echo "Restoring $BACKUP"
  docker compose exec -T db dropdb --if-exists -U injury injury_restored
  docker compose exec -T db createdb -U injury injury_restored
  docker compose exec -T db pg_restore -U injury -d injury_restored --exit-on-error < "$BACKUP"
  docker compose exec -T db psql -U injury -d injury_restored -Atc "SELECT count(*) FROM notes"
  echo "Restore finished"
)
```

Only if it ends with `Restore finished` and the count is right, swap the two. Both names change together or not at all. The replaced database stays as `injury_replaced`:

```bash
docker compose exec -T db psql -U injury -d postgres -c "ALTER DATABASE injury_ai RENAME TO injury_replaced; ALTER DATABASE injury_restored RENAME TO injury_ai"
```

Then go back to the code from before the update, or run `setup_db` again.

**Who may call the app.** Both services refuse a request that comes from another website, before they look at the session. Two optional settings change the lists, with the same names in both services:

| Setting | Default | What it holds |
| --- | --- | --- |
| `ALLOWED_HOSTS` | `localhost,127.0.0.1` | The names the services may be opened under, without a port |
| `ALLOWED_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | The web pages that may call them |

The first address in `ALLOWED_ORIGINS` is the one in the invite and reset links. An `http://` address that is not this computer can't log in: the session cookie needs HTTPS there.

A setting replaces its default list, so repeat the defaults you still need. An empty setting means the default. For example, to add your own domain:

```
ALLOWED_HOSTS=localhost,127.0.0.1,journal.example.com
ALLOWED_ORIGINS=http://localhost:5173,https://journal.example.com
```

The AI service reads them from `.env`. The TS API does not read `.env`, so set them in its terminal too. This check stops websites in a browser, not other devices: a program can send any Host it likes. Never set `API_HOST=0.0.0.0`: there is no HTTPS yet, so your network could read the session and the notes, whatever these lists say.

## Commands

| Command                                        | What it does                              |
| ---------------------------------------------- | ----------------------------------------- |
| `docker compose up -d` / `docker compose down` | Start / stop Postgres (data is kept)      |
| `uv run --env-file .env.test pytest -q -rs`    | All Python tests, and the skipped ones    |
| `uv run mypy app tests`                        | Python type checks                        |
| `uv run ruff check app tests`                  | Hidden errors, unused code, banned calls  |
| `cd api && npm test && npm run typecheck`      | TS API tests and type checks              |
| `cd web && npm run build && npm run lint`      | React build and lint                      |
| `scripts/unused.sh`                            | Code that nothing uses                    |
| `cd web && npm run test:e2e`                   | The browser test, with fake API answers   |
| `scripts/check.sh`                             | All the checks above, and what failed     |

**Accounts** are by invite only, and the app opens on Log in. To start: make an invite, open its link and choose a password. A link works once. Send it yourself, to its owner only. A user can delete their account and everything in it from Settings, at the bottom of the sidebar:

| Command | What it does |
| --- | --- |
| `uv run --env-file .env python -m app.core.accounts invite` | Prints a link to make one account, good for 7 days |
| `uv run --env-file .env python -m app.core.accounts reset <email>` | Prints a link to choose a new password, good for 1 hour |
| `uv run --env-file .env python -m app.core.accounts end-sessions <email>` | Logs that user out everywhere |
| `uv run --env-file .env python -m app.core.accounts move-data demo <email>` | Gives every note, PDF, fact and question-log row of `demo` to that account, all or nothing, and prints counts. Audit rows stay with `demo`. Back up and stop the app first |
| `uv run --env-file .env python -m app.core.audit_report --user <email>` | Who did what: 50 rows at a time, newest first, ids only. Also `--from`, `--to` (days) and `--page`. No `--user`: everyone |

Before the first browser test, download its browser once: `cd web && npx playwright install chromium`.

What each page is called and does: [feature map](docs/feature-map.md). In Claude Code, `/run-app` starts the app on the made-up notes and takes screenshots; it needs the eval database above.

Project-specific commands (benchmarks, indexing, experiments) are in each project's README.

## Tech stack

Python (FastAPI, Pydantic, uv, pytest, mypy, Ruff, Streamlit, pandas, matplotlib) · TypeScript (Express, Zod, React, Vite, Vitest, Playwright) · Postgres 17 + pgvector (psycopg 3) · pdfplumber (PDF text) · Ollama (`qwen2.5:3b`, `nomic-embed-text`, optional `llama-guard3:8b`) · sentence-transformers + PyTorch (MiniLM reranker) · MCP Python SDK (`mcp`) · Docker Compose · GitHub Actions
