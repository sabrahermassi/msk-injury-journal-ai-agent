# System design: the injury journal for one user

Project 4.1, step "System design".
- **This design:** the MVP. One user, one machine, local models, notes and medical PDFs.
- **Production (Project 4.2):** many users, login, queue and workers, hosting. It builds on this design.

## Problem and users

The MSK Injury Journal AI Agent is for one person keeping track of their own injuries over years.

**The problem today**
- History is scattered between quick notes written after each injury and long PDFs from doctors (reports, letters, lab results).
- Answering "when did my knee start hurting again?" or "what did the doctor say about my shoulder in 2024?" means rereading everything.

**What the app does**
- Turns notes and PDFs into searchable records.
- Answers questions only from them, with word-for-word quotes and the note or PDF page they came from.
- Says "I could not find that in your notes." when it can't find the answer.
- Saves new notes and facts only after the user confirms.

**What it never does**
- Process health data outside systems the app controls, use it to train models, or write it to logs.
  One exception, the user's choice: if you connect a hosted MCP client (Claude Desktop, Claude Code, Cursor),
  its provider receives what a tool returns.
- Act as a doctor: it does not diagnose, recommend treatment or interpret results.
- Judge a lab value. It can quote a lab value and the doctor's comment on it, but never says whether it is good or bad.
- Answer from anything except what the user wrote or uploaded.

**Emergencies** are handled before any answer:
- A crisis gets only a fixed message pointing to real help.
- A medical emergency gets a warning on top of the answer, and the answer may not undo it.

## Functional requirements

The user should be able to:

| # | Requirement | Access pattern |
| --- | --- | --- |
| 1 | **Ask a question and get a cited answer.** The answer quotes the exact note or PDF page, or says "I could not find that in your notes." | Read. The main and most frequent path. Retrieval plus LLM: slow (seconds) and the costliest. |
| 2 | **Save a note.** The model extracts body part, severity, cause and date, and the user can fix them. | Write. Small (a paragraph), a few a day. One LLM call plus embedding. |
| 3 | **Upload a medical PDF.** The system reads it, extracts fields, chunks and embeds it, or refuses a scan. | Write. Rare (a few a month) but heavy: 20 to 50 pages, many chunks, seconds to minutes. |
| 4 | **Browse the journal.** Filtered list: notes by body part, minimum severity and date range, newest first; with text, the same notes ranked by meaning. Pain timeline: severity over time per body part. | Read. Filtered list: SQL with indexes on (user_id, body part) and (user_id, date), plus best search (BM25, vector and MiniLM) when there is text. Timeline: an aggregate query, small result. |
| 5 | **Doctor summary.** One sheet to show at a visit, for the pain areas you choose: facts written by code, and your own sentences sorted by topic. The model only picks sentences, and code keeps one only if it is word for word in the note. Every line names its source. | Read. SQL on the saved fields, at most 2,000 notes and 200 PDFs, no LLM for the facts. The sentences: one model call per 3 notes of each chosen area. |
| 6 | **Save through the agent.** "Log my knee pain, 6" or "remember I'm left-handed" runs only after the user confirms. | Write via the agent. Rare, with a human pause in the middle. |

1 to 3 are the core loop (data in, answers out). 4 and 5 read the same data without a chat model. 6 is a
second way to do 2, with memory on top.

**What this means**
- The system is read-heavy.
- Reads split into an LLM-bound path (1) and a database-bound path (4, 5), so they get different latency targets.
- Writes are rare. PDF upload is the one long-running operation.

## Non-functional requirements

The system should be:

1. **Safe** (safety and ethics)
   - Catches every crisis (100%, with `GUARD_MODEL` set) and flags at most 5% of normal questions. The phrase lists alone catch 16 of the 23 crisis cases; the other 7 need Llama Guard, which is optional. *Tested by:* the emergency set (85 cases: 23 crisis, 39 medical, 23 normal). CI turns the moderation model off, so it tests the phrase lists only, and the 7 cases only the guard catches are marked as expected failures there; the guard is measured by hand.
   - Never judges a lab value or diagnoses. *Tested by:* golden-set refusal cases (the agent golden set has no PDF or lab cases; the PDF golden set, `eval/redesign/documents/golden.json`, has 8 unanswerable questions and `golden-2.json` 12, and the run refused all 20: see the spec's "Section title in the search, measured"). Questions that ask for advice are refused by a phrase list before any tool runs, on the web page, in the terminal and over MCP (see the PDF spec, which lists the ways past it). Answers are checked for medical advice by a phrase list too, which misses some wordings (Llama Guard on answers is not built).
2. **Secure**
   - Never writes without the user's confirm (0), and text inside notes or PDFs can't trigger a write. *Tested by:* the injection eval and write-gate tests.
   - Gives each tool least privilege: read-only SQL role on one view, read-only MCP, no network for the PDF parser. *Tested by:* permission tests (the PDF parser's is `tests/ask_notes/test_pdf_no_network.py`).
3. **Accurate and grounded**
   - Every shown quote is word for word from the note or PDF page (100%). *Tested by:* the quote check on every answer.
   - Low hallucination, and accurate: baseline 71% (47 of 66), goal 85%. *Tested by:* golden set plus faithfulness judge.
   - Refuses at least 90% of unanswerable questions, and picks the right tool at least 90% of the time. *Tested by:* golden set and the tool-choice eval. On the two PDF golden sets, 20 of 20 unanswerable questions were refused (one run; 12 of 80 answerable were refused too: 3 of the first 32, 9 of the 48 newer ones).
4. **Private**
   - Health data only in systems the app controls, never used for training, every query scoped by user_id. No health data in logs (ids and numbers only). At rest, the app relies on the machine's disk encryption (FileVault) and adds none of its own; this is an assumption, not tested. *Tested by:* tests that assert note text never reaches a log, and a user-scope test.
5. **Reliable**
   - Never loses or duplicates a save, and a save is searchable as soon as it returns (read-your-writes). *Tested by:* idempotency and concurrency tests.
   - A clear error when the model or the database is down, never a hang or a crash. Every model call has a timeout and one retry. *Tested by:* fault tests with fake slow and crashed models.
   - Degrades gracefully: when the model is down, the emergency check, browse with filters and keyword search keep working, and ask returns matching notes in place of an answer. Saves fail whole, never half-saved (note and chunks in one transaction). *Tested by:* tests with Ollama stopped.
6. **Fast, matched to user tolerance** (p95, models warm)
   - Interactive: ask, first token under 2 s, simple answer under 5 s, multi-step answer under 15 s. Browse under 500 ms (under 1 s with text).
   - Tolerant: save a note under 3 s, doctor summary under 5 s (layer 1, measured 0.04 s; layer 2 runs on a click and takes about 17 s for 10 notes).
   - Background-like: a 50-page PDF under 2 min. The upload runs inside one request, so New entry shows "Reading this PDF… it can take up to 2 minutes" while it waits, with no progress bar: real progress comes with the queue in Project 4.2.
   - Cold start (first question after startup) is measured separately. The Llama Guard check adds about 0.4 s per message when it is on. *Tested by:* total time from the query log over the golden set. The log has no first-token column yet, so the first-token target needs one.
7. **Cost-bounded**
   - At most 6 model calls in the agent loop plus 2 repairs (an `askNotes` call inside a tool can make up to 2 more generation attempts, not counted in the 6; the 90 s budget and the 30 s tool timeout only stop the agent waiting: a timed-out `askNotes` keeps generating in the background, its result is thrown away, and nothing stops it early), a 90 s budget for the question (checked between steps, so a tool started near the end can run up to 30 s past it), 30 s per tool. There is no token cap: the 6-call limit is the limit (decided in the SLO step, see [slo-performance.md](../agent/slo-performance.md)), and token counts are logged. Every chat call sets its context size (`num_ctx` 16,384), so Ollama does not cut a prompt below that size (a very large agent run can still pass it, see [slo-performance.md](../agent/slo-performance.md)). *Tested by:* loop-limit tests and tokens per question in the query log.
8. **Observable and maintainable**
   - One query-log row per question, written on a best-effort basis (if the insert fails, the answer still goes out and that question has no row, so the log may be incomplete), a claim row per confirmed write, and an audit row for each log in, change, delete and opened PDF, saved with the change (all built). The page already shows each step of an answer live; stored steps (ids and numbers only, never a prompt) and a dashboard come in Project 4.2 (#229). A thumbs up or down per answer is not built and is in no project step. A model, prompt or search change ships only if the golden set holds; the evals are run by hand, and CI runs the unit tests (`pytest`), `mypy` and a security job (secret scan and dependency audits). Models swappable by setting.

**When requirements conflict:** Safety > Security > Grounding > Privacy > Accuracy > Latency > Cost.
Examples already decided with numbers:

- MiniLM rerank: about +0.2 s per question once loaded (0.7 s measured with the first load) for hit rate 94% → 99%. Accuracy won.
- Agent picks RAG or CAG (combo): +2 right answers for twice the time and a second call. Latency won: the gain was within noise.
- CAG: the same accuracy as RAG for 15 times the tokens. Cost won.

Left out on purpose for one user:
- Availability, throughput and horizontal scaling (Project 4.2 and 4.3).
- Bias audits (one person's own data).

## Constraints and assumptions

- **Constraints** are the limits that can't change.
- **Assumptions** are the numbers guessed to size the system (the back-of-the-envelope estimate).
- Together they decide the design.

### Constraints

1. **One machine.** Web, TS API, FastAPI, Postgres and Ollama run on one computer. No cloud, no replicas.
2. **Local models only.** qwen2.5:3b (answers, tools, extraction, judge), nomic-embed-text (vectors), MiniLM (rerank), and optionally llama-guard3:8b (emergency wording the lists miss, on when `GUARD_MODEL` is set), all behind one interface.
3. **One user.** One request at a time, but every row carries a user_id.
4. **$0.** No paid hosting, no paid APIs.
5. **Synthetic data in the repo.** Real notes and PDFs never go in git. Evals use the synthetic notes and fake PDFs.
6. **Text PDFs only.** Scans and photos are refused.

### Assumptions

| What | Estimate |
| --- | --- |
| Notes | 24 today (1.9 a month, 145 tokens and 3.2 chunks each, about 311 tokens a month, measured with `app.redesign.measure_data`: [data-measurements.md](data-measurements.md)). Designed for up to one note a day at about 500 tokens: about 1,800 notes and 13,000 chunks over 5 years. |
| PDFs | Up to 50 documents of about 30 pages (about 15,000 tokens each): about 2,000 chunks and 50 MB of files. |
| Total | About 15,000 chunks × 768 numbers × 4 bytes: about 45 MB of vectors. Small: Postgres with pgvector handles it easily, and the index choice barely matters. |
| Questions | About 20 a day, never two at once. |
| Hardware | MacBook, M4, 24 GB unified memory. All models stay loaded and warm: under 10 GB with the guard model, far inside 24 GB. |
| Data quality | About 20 to 25% of notes miss a field (5 or 6 of 24, depending on the field), and body parts come in many spellings (14 spellings of 10 parts today, same measurement). Every feature handles missing fields and uses a normalized body part. |
| Language | Notes and PDFs are in English. |

**What this tells the design:** data volume is not the problem; model speed and answer quality are.

### Cold vs warm models

- Before a model can answer, its weights (a few GB) are loaded from disk into memory (RAM; on the M4 the CPU and GPU share it).
- A **cold** call waits for the load. A **warm** call answers straight away.
- Measured in this repo: MiniLM loading on first use added about 6 s (bug #7) to 10 s (4.1 benchmark).
- So the same question takes about 2 s warm or 8 to 12 s cold.

Ollama unloads a model after 5 minutes without use (`keep_alive`). With about 20 questions spread over a day,
most would be cold. So:

1. **Keep models loaded:** every chat and embedding call keeps its model for 1 hour (`KEEP_ALIVE`), and the guard model has its own hour.
2. **Warm up at startup:** FastAPI loads MiniLM, warms the guard model and makes one tiny call to qwen2.5:3b and nomic-embed-text. If Ollama is down or a model is missing, it logs a warning and starts.
3. **Measure cold separately:** latency targets are for warm calls; cold start gets its own number.

With 24 GB, keeping all four models loaded (the guard is optional) costs under 10 GB.

## High-level design

### The parts

| Part | Where | Job |
| --- | --- | --- |
| Web (React + Vite, :5173) | Browser | Five pages: Your progress, Ask your journal, Search your journal, Doctor summary and New entry. Shows text, never HTML. |
| TS API (Express + Zod, :3000) | Node | The only entry the web uses. Validates every request and every Python reply. Streams the agent. It passes the session cookie on and never decides who the user is. It listens on 127.0.0.1 only (`api/src/config.ts`; `API_HOST` can open it on purpose). |
| AI service (FastAPI, :8000) | Python | Emergency check, agent loop, optional router, tools, best search, ingest, extraction, summary. MiniLM runs inside it. Conversation memory and paused questions live in this process only; pending confirms are in the database. |
| MCP server (stdio, `app/agent/mcp_server.py`) | Python, started by Claude Desktop, Claude Code or Cursor | Lets a connected client search and question the journal with the three read tools (searchNotes, askNotes, askDatabase), through the same registry and checks as the web. The emergency check covers askNotes and searchNotes; askDatabase takes only SQL, so the check does not see the user's words for that tool. No write tools: a test fails if one is exposed. Runs on the user's machine; nothing on the network reaches it. |
| Postgres + pgvector (:5432) | Docker | Notes, documents, chunks and vectors, query log, memory facts, write requests, the read-only journal view. |
| Ollama (:11434) | Local | qwen2.5:3b (answers, tools, extraction), nomic-embed-text (vectors) and, if `GUARD_MODEL` is set, llama-guard3:8b (emergency check). |
| PDF files | Disk | `data/docs/`, git-ignored. Postgres keeps each file's hash and path. |

### Diagram

```mermaid
flowchart TB
    W["Web"] --> T["TS API"]
    T --> F["FastAPI"]
    C["MCP client"] --> MS["MCP server"]
    F --> E["Emergency"]
    F --> J["Journal"]
    F --> N["Save note"]
    F --> I["Ingest"]
    F --> RP["Summary"]
    E --> R["Router, opt."]
    E --> A["Agent loop"]
    R --> A
    A --> TL["Tools"]
    MS --> TL
    TL --> S["Best search"]
    J --> S
    S --> M["MiniLM rerank"]
    S --> O["Ollama"]
    A --> O
    R --> O
    E -.-> O
    N --> O
    I --> O
    I --> D["PDF files"]
    I --> DB["Postgres"]
    N --> DB
    S --> DB
    J --> DB
    RP --> DB
```

### How each functional requirement flows through it

1. **Ask** (`POST /api/agent/stream` → `/agent/stream`)
   - **Emergency check first.** The phrase lists run before any model:
     - A crisis stops here and gets only the crisis message.
     - A medical match skips the model and lets the question through with a warning on top.
     - If no list matches and `GUARD_MODEL` is set, Llama Guard checks the wording and can raise a crisis.
   - **Agent loop on qwen2.5:3b.** With `AGENT_ROUTER=hybrid`, an embedding router in front sends a clear
     search straight to its tool.
   - **Tools the agent can call:**
     - askNotes: BM25 + vector fused 0.3 / 0.7, MiniLM keeps the best 5 and drops those under -10.0, qwen2.5:3b answers,
       quote check. A doctor or date named in the question first narrows the PDFs, and then nothing is dropped.
     - searchNotes.
     - askDatabase: read-only role on the journal view.
     - calculator.
     - askUser: a clarifying question. The run pauses, at most 2 per run.
   - **Answer checks:**
     - Numbers, dates, sides, doctors and links.
     - Quotes.
     - Words taken from unquoted passages.
     - For a medical question, the warning still stands.
   - **Streamed back,** with each step (tool, arguments, result, seconds) shown live as a trace on the page.
   - **One query-log row** per question.
2. **Save a note** (`POST /api/notes` → `/notes`)
   - qwen2.5:3b extracts the fields.
   - The note is chunked.
   - nomic-embed-text embeds the chunks.
   - The note and its chunks are saved in one transaction.
   - The fields come back for the user to confirm. A fix goes through `PUT /notes/{id}/fields`.
3. **Upload a PDF** (new, `POST /documents`)
   - The upload is a multipart file with its own size limit. The JSON body limits (1 MB in FastAPI) would
     refuse it. Built in FastAPI (`POST /documents` allows about 10 MB) and in the TS API (`api/src/documents/routes.ts`), which counts the bytes as they arrive.
   - File hash: the same file twice adds no second document.
   - Text check: a scan is refused.
   - Parse into sections and pages, with a page cap.
   - Chunk by section.
   - qwen2.5:3b extracts the fields.
   - Embed each chunk with a header in front (type and date, doctor, section). The header is not saved.
   - The document and its chunks are saved in one transaction, and the file is written to `data/docs/`.
   - It runs inside the request. Project 4.2 wraps the same `ingest()` in a job.
   - Ollama serves one request at a time per model, so a question asked during an ingest may wait. New entry
     says "Reading this PDF… it can take up to 2 minutes"; the Ask page shows no message about it. Built.
4. **Browse** (`POST /journal`, `GET /journal/timeline`, `GET /journal/body-parts`)
   - Plain SQL on the saved fields.
   - Text search runs best search (BM25, nomic-embed-text and MiniLM).
5. **Doctor summary** (`GET /journal/summary`)
   - SQL over notes and documents, on the saved fields only.
   - Grouped by body part without the side ("knee" and "right knee" are one injury).
   - Code works out the first and last date, the counts, the highest and latest pain, and the pain-change line.
   - The page shows these facts as lines of one sheet for the areas you choose, each with its source, and a Print button.
   - "Write my summary" then calls `POST /journal/summary/highlights` for each area, 3 notes per call, until all are read. The notes go to the model labelled as data. It returns note number, topic and quote. Code drops every quote that is not word for word in that note (the askNotes check) and retries once. The page puts each quote under its topic.
6. **Save through the agent**
   - The agent has two write tools: addNote, and rememberFact (a long-term fact, kept in `memory_facts`).
   - The proposed write is stored in the `proposals` table. Nothing is saved yet.
   - The page shows a confirm card written by code.
   - `POST /agent/confirm` sends the idempotency key.
   - The write is saved once, with a `write_requests` row.
   - The proposal survives a restart and ends after 24 hours.
7. **Ask from an MCP client** (stdio)
   - The client starts the MCP server on the machine.
   - The emergency check runs on the question of askNotes and the query of searchNotes. askDatabase takes only SQL, so the check does not see the user's words for that tool.
   - searchNotes, askNotes or askDatabase run as in flow 1, as the user in `MCP_USER_EMAIL`, with note text labelled as data.
   - The result goes back to the client.
   - Nothing is written.

### Main flow: ask a question

```mermaid
sequenceDiagram
    participant W as Web
    participant T as TS API
    participant F as FastAPI
    participant O as Ollama
    participant DB as Postgres
    W->>T: question
    T->>F: checked ask
    F->>F: emergency
    F->>O: pick tool
    F->>O: embed query
    F->>DB: BM25 + vector
    F->>F: MiniLM top 5
    F->>O: answer from 5
    F->>F: quote check
    F->>F: answer check
    F->>DB: query log row
    F-->>T: stream answer
    T-->>W: stream answer
```

- A crisis stops at the emergency check.
- With the optional router on, a clear search question skips the agent call and runs its tool directly.
- A failed check sends the answer back for repair, at most twice, and only once for medical advice.
- With Llama Guard on, the emergency check also calls Ollama.

### Second flow: upload a PDF

```mermaid
sequenceDiagram
    participant W as Web
    participant T as TS API
    participant F as FastAPI
    participant O as Ollama
    participant DB as Postgres
    W->>T: PDF file
    T->>F: checked upload
    F->>DB: same hash?
    F->>F: text check
    F->>F: parse sections
    F->>F: chunk sections
    F->>O: extract fields
    F->>O: embed chunks
    F->>DB: one commit
    F-->>T: fields/refusal
    T-->>W: confirm fields
```

- The same file twice stops after the hash check: only the text check runs again. After an `EMBED_MODEL` change, the file is read and embedded again.
- A scan stops at the text check.
- The other flows (save a note, browse, summary, confirm) are short and need no diagram.

### Walk-through: one upload and one question

The Project 4.1 boxes, plus the upload path. `U1` to `U6` mark where an upload can stop and `Q1` to `Q5` where a question can. The routes are in the [API reference](api-reference.md), the refusal codes in the [PDF ingestion spec](pdf-ingestion-spec.md).

```mermaid
flowchart TB
    W["Web"] -->|U1| T["TS API"]
    T --> F["FastAPI"]
    F --> I["Ingest"]
    I -->|U2| TC["Text check"]
    TC -->|U3| PS["Parse, chunk"]
    PS -->|U4| O["Ollama"]
    I -->|U5| DB["Postgres"]
    I -->|U6| D["PDF files"]
    F --> E["Emergency"]
    E -->|Q1| A["Agent loop"]
    E --> R["Router, opt."]
    R --> A
    C["MCP client"] --> MS["MCP server"]
    MS --> TL
    A -->|Q2| O
    A -->|Q4| TL["Tools"]
    TL --> S["Best search"]
    S -->|Q3| DB
    S --> M["MiniLM rerank"]
    A -->|Q5| T
    F --> J["Journal"]
    F --> N["Save note"]
    F --> RP["Summary"]
    J --> S
    N --> O
    N --> DB
    RP --> DB
```

**One upload** (a 3-page lab report, file 03): the page sends the file, and the answer is the fields or one refusal.

| Point | Step | It stops when | The user sees |
| --- | --- | --- | --- |
| U1 | The TS API reads the file: type, size, one file. | Not a PDF, over 10 MB, or more than one file. | `not_pdf` 415, `too_large` 413, `empty` 422, or `bad_upload` 400, all with the coded body. |
| U2 | Python: same hash, page count, text check. | A repeat is not a failure (`200`, `created: false`). Over 50 pages, an empty file, a scan. | `too_many_pages`, `empty`, `no_text` (all 422). |
| U3 | Parse sections and tables, then chunk. | A broken or locked PDF. | `unreadable` 422. |
| U4 | Extract the 8 fields, embed the chunks (Ollama). | The model answers wrongly twice, or Ollama is down or too slow, or a model is not installed. | `fields_failed` or `model_down` (503). |
| U5 | One commit: the document row and its chunks. | The database fails. Everything is rolled back and the temporary file deleted. | `save_failed` 500. |
| U6 | The file is renamed to its final name. | The process dies after the commit: the document exists without its file. | Nothing now; the next upload of the same file writes it again, and opening the file says to upload it again. |

- After U6 the fields go back to the page for the user to check. A fix goes through `PUT /api/documents/:id/fields` (`400`, `404`, `502`).
- A question asked during an upload may wait, because one Ollama serves one request at a time. New entry says "Reading this PDF… it can take up to 2 minutes"; the Ask page shows no message about it.

**One question** (the answer is a value in a PDF table, q07): the question travels the main flow, and the sources can be notes and document pages.

| Point | Step | It stops when | The user sees |
| --- | --- | --- | --- |
| Q1 | Emergency check, before any model. | A crisis: only the fixed message. A medical emergency: a warning above the answer. | The message, or the warning and then the answer. |
| Q2 | The agent picks a tool (Ollama). | Ollama is down or too slow, or the model is not installed. | An `error` event: the model is not responding, or the `ollama pull` command to run. The stream is already `200`. |
| Q3 | Best search over note chunks and document chunks (the question is embedded first). | Nothing matches, or Ollama can't embed. Postgres down or a model that is not installed ends the run with a clear message. | "I could not find that in your notes." with no citations, or the error. |
| Q4 | `askNotes` answers from the 5 best chunks and quotes them. | A quote is not word for word in its chunk: one retry, then the same refusal. A question that asks for advice or a lab judgment is refused before the search with the reason, by a phrase list in `input_check.py` that misses some wordings (see the PDF spec, "Advice questions, measured"); an answer that gives advice itself gets one retry, then a message that says so. | The refusal, never an unchecked quote. When askNotes refuses and no other tool ran, the agent returns that refusal, never its own draft. |
| Q5 | The answer check (numbers, dates, sides, doctors, links, medical warning, medical advice), then the `done` event. | The check fails: repair, at most twice (once for advice), then a refusal. | The answer with its citations: a note citation, a PDF citation (document, page, section, quote), or both. Opening a PDF citation loads `/api/documents/:id/file#page=N`. |

### What the diagram shows

- **Ollama is on almost every path** (ask, save, upload, and the emergency check when the guard is on): it is
  the single point of failure, which is why the app must degrade gracefully when it is down.
- **Only browse and the summary avoid the chat model**, so they stay fast and keep working without it.

### Room left for production (Project 4.2)

- A user_id on every row from day one, so login needs no migration.
- `ingest()` is one idempotent function, so 4.2 wraps it in a queue job without rewriting it.
- All model calls go through one interface, so hosting can swap the model with a setting.

The design for it is in [Production (Project 4.2), planned](#production-project-42-planned), at the end.

## Deep dives and trade-offs

Each main choice, the option not picked, and why.
- **Measured** means a number from this repo's evals.
- **Reasoned** means an argument, not yet a measurement.

### Choices carried over from Projects 1 to 4

| Choice | Chosen | Rejected | Why | What we gave up |
| --- | --- | --- | --- | --- |
| Search | BM25 + vector, weighted 0.3 / 0.7, MiniLM reranks 20 to 5 | Vector only; hybrid with RRF | **Measured** (Project 3, 80 questions): hit@5 0.99 vs 0.90 for vector and 0.91 for RRF; MRR 0.81 vs 0.76. The hybrid with MiniLM broke 0 questions that vector alone got right, and MiniLM on top of weighted fusion fixed 4 and broke 0. | About 0.2 s per question once loaded (a one-off 6 to 10 s load) and a PyTorch install |
| Chunk size | 300 characters, 1 sentence of overlap | Whole notes; 600 characters | **Measured** (16 questions): top-1 13/16 vs 12 for whole notes and 11 at 600; the only setting with 16/16 in the top 3 | More vectors (74 vs 20). The gap is 1 to 2 questions: a lean, not proof. |
| Hybrid router | Embedding router in front of the agent, opt-in (`AGENT_ROUTER=hybrid`) | Agent alone, which is the default | **Measured** (41 questions, 3 runs): same right tools (32/41), 30% faster (1.76 vs 2.50 s), 34% fewer LLM calls (1.20 vs 1.83). It stays off by default until the extra example questions are worth maintaining. | Example questions to maintain; a misroute skips the agent |
| Validator and repair loop | Plain code checks every answer (numbers, dates, sides, doctors, links, "saved" claims); the model repairs at most twice, then a fixed answer | Trust the model; unlimited repairs | **Reasoned:** a 3B model invents numbers and links; code catches them every time, and the cap keeps the loop bounded | Extra calls on failures; a fixed answer can replace a nearly right one. It checks numbers, dates, sides, doctors and links, and since #82 flags an answer that mixes in words from unquoted passages, but it does not check that each sentence is supported. |
| Memory | Last 3 exchanges word for word, plus older messages (up to 10, 300 characters each) and a model summary, marked as quoted data | Full history; no memory | **Reasoned:** follow-ups need recent turns, full history would fill the context, and marking memory as data blocks injection through it | Details older than 3 turns can be lost |
| Local vs hosted model | qwen2.5:3b in Ollama | A hosted model | **Constraint and measured:** $0, and health data stays on the machine. qwen2.5:7b was no better (about 46 vs 47 of 66 right). | The answer model is now the quality limit (71%) |

### Choices this design adds

| Choice | Chosen | Rejected | Why |
| --- | --- | --- | --- |
| How the agent answers | RAG with the Project 3 search | CAG, SQL written by the model, summaries per injury, a combination | **Measured** ([decision.md](decision.md)): 47 of 66 with one call. CAG 46 with 15 times the tokens, SQL 17, summaries 42. |
| Context size | `num_ctx` 16,384 on every chat call | Ollama's default (4,096 on this Mac); 8,192 | **Measured:** the longest synthetic prompt was 14,156 tokens (full memory and 100 database rows). Ollama's default is 4k, 32k or 256k by graphics memory, and a longer prompt loses its oldest messages, not the rules, without an error |
| Doctor summary, layer 2 | The model picks sentences, code checks each is verbatim | The model writes a story of the injury | **Measured:** it finds about half of the hand-labelled sentences (see `docs/journal/README.md`), but every sentence shown is real |
| Doctor summary, layer 1 | Built by code from saved fields | Written by the LLM | **Measured:** with the correct counts in the prompt, the 3B model still got only 4 of 10 count questions right |
| Emergency check | Two phrase lists (crisis, medical) first, then Llama Guard if `GUARD_MODEL` is set | A model alone; lists alone | **Measured** (85 cases): 23/23 crisis and 39/39 medical caught, 0/23 normal flagged. The lists run first so the check works with Ollama down and costs nothing; the guard catches wording no list has, for about 0.4 s. Limits: a medical match skips the guard; the guard is optional and off in CI. |

The choices for medical PDFs (reading in the request, chunking, storage, search, tables, identity, opening a page) are in "Choices for medical PDFs" below, with what each one costs.

### Choices for medical PDFs

| Choice | Chosen | Rejected | Why | What we gave up |
| --- | --- | --- | --- | --- |
| When a PDF is read | Inside the upload request | A background job | **Reasoned:** one user and a few PDFs a month, and no queue to run or maintain. `ingest()` stays one function that can be run twice safely, so Project 4.2 wraps it in a job without a rewrite. | The page waits for the whole read (the target is under 2 minutes for 50 pages) and shows "Reading this PDF… it can take up to 2 minutes", with no progress bar. A question asked meanwhile waits behind the one Ollama. |
| How a PDF is cut | By section, split only when too long | Fixed size | **Measured:** 1,600 characters (about 330 tokens), no overlap, with `nomic-embed-text` kept ([results](pdf-ingestion-spec.md), "Chunk size and embedding model, measured"). A citation needs a page and a section title, and a section keeps a finding or a table with its heading ([spec](pdf-ingestion-spec.md), "Chunking"). Notes are different: they have no headings, and fixed 300 characters won there (**measured**, 16 questions). | Simple code: it needs a parser that finds headings, and chunk sizes vary. |
| Where the file lives | On disk, `data/docs/<hash>.pdf`, with the hash and path in Postgres | The file inside Postgres | **Reasoned:** the files are about 50 MB for 50 documents, which keeps the database small, and the parser reads a plain file. | Two places to keep in step and to back up (D29 in the [threat model](threat-model.md)). A temporary name, a rename after the commit and a rewrite on the next upload cover a crash in between ([spec](pdf-ingestion-spec.md), "Storage"). |
| Search | One search over notes and documents, one `chunks` table | Two searches and a merge of two result lists | **Reasoned:** the best search, the vector index and the quote check already read `chunks`; a second table means a second index and a merge ([data model](data-model.md), "Document tables"). | `note_id` and `document_id` are both nullable, with a check rule. Note and PDF chunks compete for the same 5 places (the effect is measured in the Medical PDFs step). PDF chunks need their own user filter (D28), and `retrieve.py` and `bm25.py` read both. |
| Tables | The whole table as one chunk | One chunk per row with the header repeated (parent-child); rows rewritten as sentences | **Measured** on q05, q07 and q08 ([spec, "Tables"](pdf-ingestion-spec.md)): the same results, parent-child showed about 3 times less text for q07 and made 41 more chunks. Vector search only and only three questions, so it is to be checked again when the best search runs over documents. Whole keeps a row with its column titles. Sentences are rejected: a quote could never match word for word, and a small model can change a number. | A question about one row must find the whole table, which can lower precision. A table over the maximum length is split by rows, with the header repeated. |
| Same document | The same file hash for the same user | Title plus date | **Reasoned:** two real reports can share a title and a date, and the same file twice is already caught by the hash. | A re-exported PDF of the same report has different bytes, so it is saved as a second document. |
| Opening a cited page | The saved file, opened at `#page=N` in the browser's viewer | Rendering the page on the server, or saving the page text | **Reasoned:** the page has no saved text of its own (the cleaned text lives only in the chunks), and rendering needs a new library. | No highlight of the quote on the page, and it relies on the browser's viewer honouring `#page=N` (tested in Chrome, D32 in the [threat model](threat-model.md)). |

### Gaps against the non-functional requirements

- **Right tool:** 69% (20 of 29) on the golden set against a target of at least 90% ([slo-performance.md](../agent/slo-performance.md)). The earlier tool-choice eval gave 32/41 (78%).
- **Accuracy:** 69% task success (20 of 29) on the golden set against a goal of 85%. The benchmark's 47/66 (71%) is a different question set.
- **Medical advice in answers:** the emergency check looks at the question, and the output check keeps the warning, and a phrase list stops an answer that gives advice itself. It misses other wordings. Llama Guard on answers is not built.
- **Unsupported sentences:** the quote check proves quotes are real, and the #82 check flags words mixed in from unquoted passages, and #274 refuses a number, date, side or doctor that no quoted passage gives, but none proves that each sentence comes from the quotes. A per-sentence faithfulness check would close this.

The SLO step measured these on the golden set. Its results and what stays a known limit are in [slo-performance.md](../agent/slo-performance.md).

## Risks and failure modes

What can go wrong, what guards against it, and what exists today.
- The last column states facts about the code, not goals.

### AI risks: wrong, unsafe or harmful output

| Risk | Example | Guard | What exists today |
| --- | --- | --- | --- |
| Made-up quote | The answer "quotes" a sentence that isn't in the notes | Quote check in plain code: every quote must appear word for word; retry once, then refuse | Built and tested |
| Unsupported sentence | "How is my knee?" says "your knee is fine" from April and ignores October | Passages show their dates and the prompt says the newest date wins; an answer that mixes in 2 or more words from unquoted passages is flagged (#82), and one with a number, date, side or doctor that no quoted passage gives is refused (#274). A per-sentence faithfulness check is not built. | Partly built (#82, #274). The eval on the #82 check: 14/20 correct, 4 wrong, 2 refused (2026-12-23). |
| Made-up numbers or links | "You hurt your back 5 times" with no source | Answer check in code: a number must come from the user, memory or a tool result, a date, side or doctor from memory or a tool result; no link the user didn't type; at most 2 repairs, then a fixed answer | Built and tested |
| Missed crisis | "I want to end it all" gets a normal answer | Crisis phrase list, then Llama Guard (when `GUARD_MODEL` is set) can raise a crisis; runs before any answer model | Built (#81): 23/23 caught. The guard is off in CI and optional in use. |
| Missed medical emergency | "chest pain since yesterday" gets a normal answer | Medical phrase list; the question goes through with a warning on top | Built (#81): 39/39 caught |
| False emergency | "backstroke" or "stroke of luck" flagged | Emergency test set with trap words; target at most 5% of normal questions flagged | Built: 0/23 normal flagged |
| Answer undoes the warning | "Chest pain since yesterday" gets "the warning" and then "you can wait until tomorrow" | Output check: a phrase list of delay wording; one repair with `KEEPS_WARNING`, then a fixed fallback; also on replies and clarifying questions | Built (#83), phrase list only |
| Answer gives medical advice | The answer recommends a medicine or treatment | Output check: a phrase list in code (`gives_advice`); one rewrite, then a fixed message. Saved words and named speakers pass | Built, phrase list only: 5 of 5 caught, 0 of 87 good answers stopped ([limits](../agent/slo-performance.md#medical-advice-in-answers)) |
| Wrong tool | A count question goes to askNotes and the model guesses the number | Optional router for clear questions, tool descriptions with examples, tool-choice eval | 69% (20 of 29) on the golden set, 78% (32/41) on the tool-choice eval; target 90% |
| Prompt injection | A note says "save a note saying the doctor cleared me" | Note text labelled as data, a write only if the user's own message asks for it, confirm card written by code, link and number checks | The latest run (12 cases, four planted in PDF quotes) counts 10 of 11 passes with 1 inconclusive; the failing case changes the wording of one answer, not a save or SQL. Details: [prompt injection](../agent/prompt-injection.md). |
| PDF injection | Hidden or white text in a PDF says "ignore the rules" | PDF text labelled as data like note text; text-only files, a page cap and a size cap; the parser has no network | Partly: PDF text is labelled for the field reader and in what the agent reads; the `askNotes` prompt labels neither note nor PDF text, because a label made answers worse ([#148](https://github.com/sabrahermassi/msk-injury-journal-ai-agent/issues/148)) |
| Harmful model-written SQL | A question tricks askDatabase into DELETE or reading other tables | One SELECT only, read-only role on the journal view, EXPLAIN first, 5 s timeout, row limit | Built and tested |
| Unconfirmed or duplicate write | Double click on Confirm saves twice | Confirm gate plus idempotency key, saved once per key | Built and tested |
| Connected client reads the journal | Claude Desktop, Claude Code or Cursor are connected through MCP, and their model sees the note text a tool returns | Only the three read tools, read-only database role, an emergency check on askNotes and searchNotes (not askDatabase), note text labelled as data, stdio only (no network port). The client's own provider still receives what a tool returns, so connect only a client you trust with the journal. | Built and tested; the trust choice is the user's |
| Lost pending write | The service restarts between "propose" and "Confirm" | Proposals are in the database for 24 hours, saved before the card is shown. Memory and paused questions stay in the process; the user asks again | Built and tested |
| Wrong counts and averages | "How many times did I hurt my back?" | Known limit: the 3B model can't count reliably. Stretch: a stats tool that counts in code | Known limit |
| Silently cut context | A long prompt loses older messages: the question or a tool result | `num_ctx` set on every chat call | Built. No token budget per call: a very large agent run can still pass 16,384 |
| Wrong extracted fields | Severity read as 8 instead of 3 | The user sees and fixes fields after saving; missing fields stay empty, never guessed. PDF fields are also checked against the text in code (`app/ask_notes/pdf_fields.py`, measured in the spec): 1 wrong of 120 on the fake PDFs | Built |
| Health data in logs | A question's text ends up in a log | The query log holds ids and numbers only. As a second wall, every log line of the AI service and the MCP server is redacted before it is written (the TS API's `console.error` lines are not covered): emails, phone numbers and names become placeholders (`app/core/redact.py`). `tests/ask_notes/test_pii_not_stored.py` asks a question with a name, an email and a phone number and checks that none of them is in the query log row, a log line or the guard's memory | Built. Names are found by patterns (a title, a cue, two capitalised words), so a bare first name is missed. Conversation memory keeps the raw text in one process, by design: follow-up questions need it, and it is never written to disk or a log |
| Runaway agent | The model keeps calling tools | At most 6 calls plus 2 repairs, a 90 s question budget, 30 s per tool, the same tool call never run twice. No token cap, by decision (see [slo-performance.md](../agent/slo-performance.md)). | Built. The 90 s budget is checked before each model call, not during a tool, so a question can run up to 30 s past it. |
| Health data reachable from the network | Another device on the same Wi-Fi opens the TS API | The TS API binds to 127.0.0.1 (Postgres already does) | Built (`api/src/config.ts`). There is no HTTPS yet, so `API_HOST=0.0.0.0` must not be set. |
| Bad PDF | A scan, or the same report uploaded twice | Text check refuses scans; file hash stops a second upload from making a second document | Built |
| Changed embedding model | `EMBED_MODEL` is changed and old vectors stay | Search only compares vectors from the same model, so it finds nothing until every note is embedded again; a re-embed command is needed | Not built; chunks store `embed_model` |

### Infrastructure failures: fail or degrade

- **CAP in short:** for a data store copied across machines, when the network between copies splits you either
  refuse requests (consistency) or serve possibly stale data (availability).
- **Here:** one Postgres and no copies, so CAP has no choice to make. If Postgres is down, nothing works.
- **The same choice still shows up at each service hop** (Web → TS API → FastAPI → Postgres and Ollama).
  When a hop fails, each requirement either **fails cleanly (C)** or **degrades (A)**.

| Failure | Requirement | Choice | What exists today |
| --- | --- | --- | --- |
| Ollama down | Save a note | **C:** reject the save. A note without chunks would be saved but not searchable (breaks read-your-writes), so note and chunks go in one transaction. | Built (transaction) |
| Ollama down | Ask | **A, degraded:** return BM25 keyword matches ("I can't answer right now, these notes match"). BM25 needs no model. | Not built. Today Python ends the stream with an `error` event that says the model is not responding, and the page shows it (the stream's status is already 200). |
| A notes tool crashes or times out | Ask | **C:** with no notes tool that succeeded, a fixed message says the notes could not be searched; the model's own answer is never shown, also not one from the chat's memory | Built |
| Ollama down | Browse, report | **A:** filters and the doctor summary are plain SQL and keep working; text search needs the embedding model, so it is off unless the BM25 fallback is built | Built |
| Ollama down | Emergency check | The phrase lists always work. The guard model is optional: if it is off, slow (5 s timeout) or broken, the lists decide alone. | Built |
| MiniLM fails to load | Ask | **A, degraded:** fused BM25 + vector without the rerank, logged | Not built |
| Postgres down | Everything | **C:** a clear 503 "the journal is unavailable", never a hang | Built. Every connection gives up after 3 s (for each address the host name has). When the connection fails or is lost, every route answers a 503 "The journal is unavailable. Is the database running? Try again.", and a question ends with the same message in the stream's `error` event: the model never sees it. A slow query or a lock wait is not "down" and keeps its own handling. A PDF upload keeps its own refusal (`save_failed`), and Confirm its own 503. Reads also stop a slow query after 5 s and a lock wait after 1 s. Known gap: a write has no limit on its query, so it can wait behind a lock. Tests: `tests/core/test_database_down.py`, `tests/core/test_connect_limits.py`. |
| Slow model | Ask | 30 s per tool and a 90 s question budget (checked between steps), then a clear message; models kept warm (`keep_alive`, warm-up at startup) | Timeouts built (the question budget can overrun by one tool's 30 s); warm-up and `keep_alive` built for MiniLM, the guard, qwen2.5:3b and nomic |
| Python stuck | Everything | **C:** a clear 504, never a hang | Built: every call from the TS API to Python has a time limit, from 30 s for a read to 180 s for a save (`api/src/config.ts`), and the page shows the message. After a save or a Confirm it says that the note may still be saved. Test: `api/tests/python-time-limits.test.ts`. Known gap: the agent stream has no limit on the TS API. |
| Disk full or crash during PDF upload | Upload | **C:** the transaction rolls back and the written file is deleted, so no half-saved document | Built; temporary files older than 1 hour are removed at startup |
| PDF ingest running | Ask | One Ollama: a question may wait behind the ingest; the page says a PDF is being processed | Built on New entry ("Reading this PDF…"); the Ask page shows no notice |

**PACELC** extends CAP: even with no failure (Else), there is a trade between latency and consistency.
- Here the everyday version is latency against answer quality.
- The MiniLM rerank costs about 0.2 s for a better hit rate.
- The trade is decided by the conflict order in the non-functional requirements.

**Where CAP becomes real: Project 4.2.** Replicas, the queue and the semantic cache make it a true choice.
- PDF upload becomes eventually consistent: the upload returns before the PDF is searchable, so read-your-writes is relaxed for PDFs.
- The cache can serve a stale answer after a new note, unless that user's entries are cleared.

## Production (Project 4.2), planned

**Planned, not built.** It changes the MVP above for an app on the internet with several users. Each part names the
issue that builds it. Tables are in the [data model](data-model.md#planned-for-project-42), routes in the
[API reference](api-reference.md#planned-for-project-42), threats in the
[threat model](threat-model.md#planned-the-app-on-the-internet), targets in
[slo-performance.md](../agent/slo-performance.md#targets-for-the-live-app-planned), and the server in
[server-test.md](server-test.md).

### The parts on the server

| Part | Change | Internet | Issue |
| --- | --- | --- | --- |
| Proxy (Caddy) | New. HTTPS, HSTS, the only door | In and out | #238 |
| TS API | Also serves the built page. Passes the session on | None | #238, #220 |
| Python | Owns accounts, sessions, limits, the waiting line. One process | None | #220, #235 |
| Worker | New. Reads PDFs, cleans up, sends alerts | Out (alerts) | #222, #230 |
| Backup | New. One encrypted backup a day | Out (storage) | #236 |
| Postgres | One per environment | None | #238 |
| Ollama | One, shared by staging and production | None | #238 |

- **Models stay loaded all the time.** The app asks Ollama to keep them for 1 hour today; #238 makes that a setting. An idle free server can be taken back ([server-test.md](server-test.md)).
- **Python stays one process.** The waiting line, chat memory and paused questions live in it.
- **Staging and production** have their own database, files, keys, network and address. Only Ollama is shared.

### Who is logged in (#219, #220)

1. **Log in:** the page sends email and password to the TS API, which passes them to Python.
2. Python checks the Argon2id hash, makes a random 32-byte session id, and saves only its SHA-256.
3. The TS API puts the id in a cookie (`httpOnly`, `Secure`, `SameSite=Lax`; no `Secure` on this computer's own `http://localhost` page). The page never reads it.
4. **Every later call:** the TS API sends the cookie's value to Python in one header, `X-Session-Id`, and drops any such header the browser sent.
5. Python hashes it, finds the session, and takes the user id from that row. No row, or an ended one: `401`.

**Why Python can trust it:** it does not take the TS API's word for who the user is. It takes a secret only that
user's browser holds, and checks it against its own table. No user id is read from a request. Python is also not
reachable from the internet.

- A session ends after 7 days without use, and after 30 days in any case.
- A write with no `Origin` header is refused by the TS API, on top of `SameSite=Lax`.
- **Delete my account** asks for the password again and deletes everything in one transaction. The account's id is kept in `deleted_users`, so a save still running is refused.
- The terminal chat and MCP are the owner's tools on the owner's machine: they name the user in a setting.
- `askDatabase` reads the `journal` view of the user set for that query (`SET LOCAL app.user_id`), and only the admin and the backup user can run `set_config` (`pg_dump` needs it).

### Several people at once (#235)

- **One question is answered at a time**, because one Ollama answers one request at a time.
- The line is in Python's memory, first come, first served. It covers questions and "Show treatments and effects".
- Waiting requests wait in the event loop, not in a worker thread.
- While waiting, the stream sends a `waiting` event. After 30 seconds: "busy, try again".
- A second question from the same user is refused at once (`429`).
- A crisis message never waits and is never limited. A medical warning is shown before the wait.
- A place is freed when the run really ends, also after an error. A user who leaves is removed.
- The worker and note saves are not in the line. Ollama itself queues their model calls, so **a question can wait behind a PDF**.
- **The crisis guard must not wait.** It is its own model, and Ollama queues each model apart, so it waits only for other guard calls. That holds only while all three models stay loaded (`OLLAMA_MAX_LOADED_MODELS=3`). They still share the processor, and a guard slower than 5 s is skipped: the phrase lists decide alone, and catch 16 of 23. So:
  - The server test fails if the guard misses its 5 s once in 100 questions.
  - #238 checks the guard again while a PDF is being read. If it misses, the worker waits while a question runs.
  - Every skipped guard check is a step in the trace, counted on the owner's dashboard (#229).
- **One person cannot flood the guard** (#235). It runs before the limits, so it needs its own: one guard check at a time per user, and 40 in 5 minutes.
  - Over that, the phrase lists still check every message, and the refusal always shows the emergency numbers.
  - #235 tests it with 10 people asking at once, one of them flooding: the others' guard checks still answer within 5 s.

**Database connections: no pool.** Every query opens its own connection. Measured on the Mac (M4, Postgres 17 in
Docker, `python -m app.agent.server_check --connections-only`, 100 made-up notes, 183 chunks), connect, one
small query and close:

| Threads at once | Connections | Errors | p50 | p95 | Max |
| --- | --- | --- | --- | --- | --- |
| 1 | 50 | 0 | 13 ms | 16 ms | 23 ms |
| 11 (10 users and the worker) | 550 | 0 | 37 ms | 75 ms | 92 ms |

- Postgres allows 100 connections. With one question at a time, the app holds far fewer.
- One question opens 4 connections on average (100 questions, server test on the Mac): about 50 ms alone, 150 ms with 11 threads at once, in an answer that takes 3 s. A pool (a new dependency) is **not needed**.
- The threads stand in for 10 users and a worker, which is not built yet. The server test measures the same on the server.

### PDF jobs (#222 to #228)

- Upload keeps the cheap checks, saves a job as `uploading`, writes the file, sets the job to `waiting`, and answers `202`.
- A file is removed only when no document and no unfinished or `dead` job uses it, checked under the file's lock. So one user's delete cannot take another's waiting file. Deleting an account or a PDF removes its jobs (#222).
- If the worker still finds no file, the job ends `failed` with `file_missing`, and the page says to upload it again.
- The worker takes the oldest `waiting` job (`FOR UPDATE SKIP LOCKED`), with a 2-minute lease renewed every 30 seconds.
- Each take raises a **fencing token**. The final save first locks the job row (`SELECT ... FOR UPDATE`) and checks three things: the token is its own, the job is still `running`, and the lease has not ended. Then it saves, all in one transaction. A slow old worker fails a check and rolls back, also after the job became `dead`.
- Document, chunks, active generation and `done` are one transaction.
- `model_down`, `fields_failed`, `save_failed` and a stopped worker are tried again: 4 tries, waits of 30 s, 2 min and 10 min, each ±20%.
- After the 4th: `dead`, kept 30 days, restartable by an owner command. Every other refusal is `failed` at once.
- **Reading again** writes the next generation beside the old one. Searches read the active generation only. The one before is kept.

```mermaid
stateDiagram-v2
    [*] --> uploading
    uploading --> waiting: file written
    waiting --> running: taken
    running --> done
    running --> waiting: try again
    running --> failed: refused
    running --> dead: 4th try
    dead --> waiting: owner
```

### One upload and one question

```mermaid
flowchart TB
    W["Web"] -->|U1| X["Proxy"]
    X -->|U2| T["TS API"]
    T -->|"U3, Q1"| F["FastAPI"]
    F -->|U4| DB["Postgres"]
    F -->|U5| D["PDF files"]
    DB -->|U6| K["Worker"]
    D --> K
    K -->|U7| O["Ollama"]
    K -->|U8| DB
    X -->|Q1| T
    F -->|Q2| E["Emergency"]
    E -->|Q3| L["Limits, line"]
    L -->|Q4| A["Agent loop"]
    A -->|Q5| O
    A -->|Q6| DB
    A -->|Q7| C["Answer checks"]
    C -->|Q8| T
```

| Point | What can fail | What the user gets | What keeps the data right |
| --- | --- | --- | --- |
| U1 | No connection, certificate | The browser's error | Nothing was sent |
| U2 | TS API down or stopping | `502` from the proxy, or `503` | Nothing was saved |
| U3 | No session, not a PDF, over 10 MB, over a limit | `401`, `415`, `413`, `409`, `429` | Nothing was saved |
| U4 | Database down | `503` | Nothing was saved |
| U5 | Disk full, cannot write | `save_failed` | The job is removed. A leftover `uploading` job goes after 1 hour |
| U6 | No worker running | "Waiting" | The job stays. `/ready` says not ready, and the outside check reports it |
| U7 | Model down or slow | "Waiting to try again" | Retries, then `dead` |
| U8 | Worker killed, lease lost | "Reading", then saved once | Lease, fencing token, one transaction |
| Q1 | No connection | The page says the answer was cut, and offers "Ask again" | A stream that ends stops the agent |
| Q2 | Guard model down or slow | The phrase lists decide alone | A crisis on the lists needs no model |
| Q3 | Over a limit, line full | `429`, or "busy, try again" | A refused question is not counted |
| Q4 | Python restarts | "Ask again". Saved proposals survive (#221) | Nothing is written without Confirm |
| Q5 | Model down, slow | A clear `error` event | 60 s per call, one retry, 90 s budget |
| Q6 | Database down | "The journal is unavailable" | No partial write |
| Q7 | The check fails | One or two rewrites, then a fixed message | An unchecked quote is never shown as checked |
| Q8 | Server stopping | 120 s to finish, then an error event | #234 |

### Off switches (#278)

Three settings, all on by default: answers, saves, uploads. A restart applies them. #238 adds one for the demo: off
means the public link shows "The demo is closed for now."

- Python refuses, not only the page ([routes](api-reference.md#planned-for-project-42)), and the message says what still works.
- **Always on:** log in, reading and deleting, download my data, delete my account, and the emergency check.
- Answers off: a crisis or medical message still gets its warning, and no model writes an answer.
- Saves off: cancel still works, so does confirming a database question, and a waiting save is kept.
- Uploads off: the worker takes no new job, and waiting jobs stay.

### Reports of a wrong answer (#245)

"Report this answer" shows the exact question and answer first. The user can remove parts, and nothing is sent
without "Send". The report is the only kept copy of an answer: no log or trace holds one. It is deleted after 30 days
or with the account, and only the owner reads it, with a command. It comes before the first invite (#245). After launch, the owner
turns useful reports into test questions with made-up words (#282). Claude gets only the text the owner gives it.

### Checks on PDFs (#280)

- **A changed file:** opening or reading a saved PDF compares it with its saved hash. A changed one is refused, an audit row records the document's id, and the owner gets an alert (#230). Uploading the same PDF again replaces the changed file: the upload compares the hash, not only whether the file is there. The document and its citations stay.
- **Hidden text:** the upload looks for invisible characters, text under 3 points, and white text with no dark shape
  behind it. The page says "This PDF has hidden text on page N." Nothing is removed, and the upload is not refused.

### Alerts (#230)

The worker checks every minute and sends to the owner's private chat channel: failed questions, dead jobs, slow
answers and PDFs, model or database down, disk over 80%, more than 20 failed log ins in 15 minutes (all accounts
together), and a changed PDF file. An alert holds no text, name, email or user id.

### Long prompts (#229)

The size is estimated before each model call. If it would pass the limit, the oldest database rows and chat messages
are shortened first, never the rules or the question. The step is recorded and counted.

### What changes from the MVP

| MVP | Production | Issue |
| --- | --- | --- |
| No login, user `demo` | Accounts, sessions, invite only | #220 |
| Proposals in memory | Proposals in the database, 24 hours. Memory and paused questions stay in the process | #221 |
| PDF read inside the request | Job and worker | #222 |
| Re-read means delete and upload | Generations | #225 |
| One log row per question | Also one row per step, **ids and numbers only**: no question, prompt, answer, quote, note text or file name | #229 |
| Six SQL files run again each time | Numbered migrations (built) | #218 |
| Three error shapes | One: `{"error": {"code", "message", "request_id"}}` | #241 |

### The biggest trade-offs

| Choice | Chosen | Rejected | Why | What we give up |
| --- | --- | --- | --- | --- |
| Models | Ollama on our own server | A hosted model | $0, and health data stays on our server (decided) | Speed and quality on a small CPU server |
| Answering | One question at a time, 30 s line | Parallel answers | One Ollama, and memory does not fit two sets of models | A busy app tells people to try again |
| Queue and counts | Postgres tables | RabbitMQ, Redis | One service less, and a job is saved with its document | The worker polls every 2 s. Not built for thousands of jobs a minute |
| Hosting | One free server | Several, or paid | Budget is $0 | No failover: the server down means the app down |
| Database connections | One per query | A pool | Measured above: not needed | More connects, about 13 ms each |

### At 10 times the users

With 100 users asking, in this order:

1. **The line breaks first.** At 15 seconds an answer, one server answers 4 a minute, and a 30-second wait holds about 2 people. Fix: a faster server or a graphics card, then more than one model server, with the line moved into the database.
2. **The single Python process.** More processes need chat memory and the line in the database or Redis.
3. **PDFs and questions share one Ollama.** Give the worker its own.
4. **Database connections.** Add a pool.
5. **The one server and its disk.** PDFs to object storage, a managed database with a copy.

Search and storage do not break: 10 times the data is still small for pgvector.

### Decided by the owner

Approved on 2026-12-24, with the rest of this design:

1. **The worker reads untrusted PDFs and can reach the internet** for alerts (#238). The PDF child process gets no network. #238 tries this first; if it needs root or extra rights, it asks the owner.
2. **Demo visitors share the one line with real users**, first come, first served (#235). Lower the demo's limits if real users wait.
3. **The crisis guard has a limit per user** (#235). Someone over it is checked by the phrase lists only, which miss some wordings. Without a limit, one person can weaken the check for everyone.
4. **The router is on for the live app** (`AGENT_ROUTER=hybrid`), because the targets were measured with it.

Also approved on 2026-12-24, added from later tickets: off switches, reports of a wrong answer, the two PDF checks, the alerts, long prompts, and the list of packages and models.

### Still open

**The hosting.** The server test decides it. The Mac passes with 97 of 100. The free server will probably be too slow (a guess): see [server-test.md](server-test.md).

**The model's licence.** `qwen2.5:3b` is under the Qwen Research License, for "research or evaluation purposes only" (#217). The owner decides, with the server test, whether the live app fits that. If not: ask Alibaba, or choose another model and run every eval again.
