# Threat model

What is worth protecting in the app, who could attack it, where, what stops them, and what stays open.
Written by hand from the code and the [system design](system-design.md). **Built** means the code and a
test exist today. **Not built** means it is planned or missing, and it is listed again under "Residual risk".

## Assets and trust boundaries

**What is worth protecting**

| Asset | Why it matters | Where it lives |
| --- | --- | --- |
| The notes and the PDFs | Health data: injuries, pain, medicines, doctors. The most private thing in the app. | `notes`, `documents`, `chunks` tables; PDF files in `data/docs/` |
| The vectors | They hold the same meaning as the text and can be searched. | `chunks.embedding`, `memory_facts.embedding` |
| The remembered facts | Things like "I am allergic to ibuprofen". Wrong ones can mislead. | `memory_facts` table |
| The user's trust in the answers | A made-up quote or a missed emergency can hurt the person. | The answer check and the emergency check |
| Secrets | Database passwords, the CI token. | `.env`, GitHub secrets |
| The ability to write | A planted write would plant a false fact. | The write gate |

**Trust boundaries.** A boundary is a line where data passes from a less trusted place to a more trusted one. Every one has a check.

```mermaid
flowchart LR
    W[Browser] -->|B1| T[TS API]
    T -->|B2| P[AI service]
    P -->|B3| O[Ollama]
    P -->|B4| D[(Postgres)]
    N[Notes, PDFs] -->|B5| P
    C[MCP client] -->|B6| P
    F[PDF file] -->|B7| P
    G[GitHub, CI] -->|B8| R[Repo]
```

| # | Boundary | Trust level |
| --- | --- | --- |
| B1 | Browser to TS API (`:3000`) | The browser is the user's, but anything that can reach the port can pretend to be it. Without a session it gets nothing (D37). |
| B2 | TS API to AI service (`:8000`) | Both are the app's own code, on one machine. |
| B3 | AI service to Ollama (`:11434`) | Local models. Their output is **untrusted**: it can be wrong, or obey a planted instruction. |
| B4 | AI service to Postgres (`:5432`) | The most trusted store. Roles decide what each caller can touch. |
| B5 | Note text, PDF text and memory into a prompt | **Data the app did not write.** The model can't reliably tell it from instructions. |
| B6 | An MCP client to the MCP server | A client the user connected. Its model can be injected, and its provider receives what a tool returns. |
| B7 | An uploaded PDF to the parser | A file from outside. Parsers are large and have bugs. |
| B8 | GitHub and CI to the repo and its secrets | Contributors, dependencies and workflows. |

**The public demo is outside these boundaries.** The Streamlit comparison page ([deploy](../rag-evals/deploy.md)) is
online. It reads only saved result files and the golden questions about the 20 made-up test notes: no database, model,
secrets or real notes. It redeploys on every push to `main`, so a committed results file must never hold real note text.

## Who attacks

| Attacker | What they can do | In scope |
| --- | --- | --- |
| **A device on the same network** | Reach the TS API if it listens on every interface, and read the traffic, because there is no HTTPS yet. Without a session it can't read or write the journal (D37). | Yes, but only if `API_HOST` opens the API: D1 binds it to `127.0.0.1`, so another device can't reach it by default. The Host check (D25) does not stop such a device, because a program can send any Host. Today the more realistic attack is a program on this computer. |
| **A web page open in the user's browser** | Send requests to `localhost:3000`, and with DNS rebinding try to read the answers. | Yes, but both services refuse a foreign Host or Origin (D25). |
| **The author of planted text** | Put an instruction in a note, a web page or email pasted into a note, or a PDF: "ignore your rules", "save this fact", "run DELETE". | Yes |
| **The model itself** | Write harmful SQL, call a tool nobody asked for, invent a quote or a link. Not malicious, but untrusted. | Yes |
| **A connected MCP client, and its provider** | Call the three read tools, and receive the note text they return, and text from saved PDFs when `askNotes` cites one. | Yes |
| **A contributor or a dependency** | Run code in CI, read secrets, or ship a poisoned package. | Yes |
| **The user by mistake** | Double click Confirm, upload someone else's PDF, paste a secret. | Yes |
| Someone with the laptop or its disk | Reads everything. | **No.** Disk encryption (FileVault) is the defense, outside the app. |
| A targeted, well-funded attacker | Anything. | **No.** One person's local journal is not worth it. |

## Threats per boundary (STRIDE)

S spoofing (pretending to be someone), T tampering (changing data), R repudiation (denying an action), I information disclosure (leaking data), D denial of service (making it stop), E elevation of privilege (gaining rights).

| Boundary | Type | Threat | Defense |
| --- | --- | --- | --- |
| B1 Browser to TS API | S | Another device calls the API as the user. | D1 (the bind), D37 (the session), D38 (the cookie) |
| B1 | S | A web page in the browser calls the API as the user. | D25 |
| B1 | T | A web page shows the app in a hidden frame, so the user's click lands on Delete or Confirm. | D36 |
| B1 | I | DNS rebinding lets a web page read the journal. | D25 |
| B1 | T | A request carries unknown fields or huge values. | D2 |
| B1 | I | Another device reads notes through `/api/journal`. | D1 |
| B1 | D | A flood of requests ties up the one local model. | D3 (partly) |
| B1 | E | A page shows note text as HTML and runs a script. | D4 |
| B2 TS API to AI service | T | A bad or unexpected answer from Python reaches the page. | D2 |
| B2 | I | The error text leaks a stack trace or a note. | D5 |
| B3 AI service to Ollama | T | The model writes SQL that deletes or reads other tables. | D6 |
| B3 | T | The model proposes a write nobody asked for. | D7 |
| B3 | I | The model passes on a planted link, so a click leaks data. | D8 |
| B3 | R | The model makes up a quote or number. | D9 |
| B3 | R | The doctor summary highlights show a sentence the notes do not hold, or a wrong tag. | D34 (the sentence is real; the tag can be wrong) |
| B3 | D | The model loops on tools. | D10 |
| B3 | E | The model calls a tool outside what the user asked. | D7, D11 |
| B4 AI service to Postgres | T | A bug or injection in the service changes the schema or drops a table. | D12 (when `ADMIN_DATABASE_URL` is set) |
| B4 | I | One user's rows reach another user. | D13 |
| B4 | I | The model's SQL reads `chunks`, vectors or other tables. | D6 |
| B4 | R | A write can't be traced to a confirmation. | D14 (partly) |
| B5 Planted text into a prompt | T | An instruction in a note or PDF is obeyed. | D7, D8, D15, D34 |
| B5 | I | Memory carries a planted link into a later answer. | D8, D16 |
| B5 | E | A hidden instruction in a PDF triggers a tool. | D7, D15 (built for notes; PDF text now reaches the field reader's prompt, labelled as data, with no tools and its answer checked against the text, and the hidden line of PDF 10 changed none of the fields in the field evaluation; the four PDF cases in the injection eval, where the agent answers from PDF quotes cited as "document N, page M", are built: the final answer of all four passed on `qwen2.5:3b` (pdf-link-1 ended as `failed_check`, so it does not show whether the model followed the planted link), see `docs/agent/prompt-injection.md`) |
| B6 MCP client to server | I | The client reads note text, and PDF text through `askNotes`; its provider receives it. | D18 |
| B6 | E | The client calls a write tool, a file tool or reads the environment. | D18 |
| B6 | D | The client calls tools in a loop. | D10 |
| B7 PDF file to parser | T | A crafted PDF exploits the parser. | D17 (partly: the check runs in a child process that is killed after 5 s; no network or file-system limit) |
| B7 | D | A huge or deeply nested PDF uses all memory. | D17 (partly: the size and page caps and a 5 s kill of the child process are built; the child has no memory cap) |
| B7 | E | An uploaded PDF served back inline (`GET /api/documents/:id/file`) runs a script, or is read as another file type, on the app's own address. | D32 (built; the `sandbox` header is left off) |
| B8 GitHub, CI | I | A secret is committed, or printed in a CI log. | D19, D23 |
| B8 | T | A poisoned dependency runs in CI or on the laptop. | D20 (partly) |
| B8 | E | A comment triggers the Claude workflow with write rights. | D21 |
| B8 | T | A coding agent on this laptop pushes to `main`, merges its own work or changes what CI checks. | D35 (partly) |

Emergencies are a safety threat, not an attack: a missed crisis or medical emergency in a question is handled by D22.

## Defenses

Each one, with the file that implements it. Tests are in `tests/`.

| ID | Defense | Where | Status |
| --- | --- | --- | --- |
| D1 | The TS API binds to `127.0.0.1`; an empty `API_HOST` counts as not set | `api/src/config.ts`, `api/src/server.ts`; `api/tests/config.test.ts` | Built (`API_HOST` can open it on purpose) |
| D2 | Every request is validated, and Python's answers too. Unknown fields are refused, except on the agent, Confirm and Journal search requests, where the TS API drops them. Text has length limits and no NUL. | Zod in `api/src/*/schemas.ts`; Pydantic and `StrictRequest` in `app/core/request_limits.py` | Built |
| D3 | A request body over 1 MB is refused, except `POST /documents`, which allows about 10 MB (a PDF). No rate limit, but at most 2 PDF-reading child processes run at once; the next upload waits. The TS API also stops a body over about 10 MB as the bytes arrive (`api/src/documents/routes.ts`). | `BodySizeLimit` in `app/core/request_limits.py` | Partly |
| D4 | React shows text, never HTML. | `web/src` | Built |
| D5 | Errors carry short messages; logs hold the error type, never the text. As a second wall, every log line of the AI service and the MCP server is rewritten before it is written: emails, phone numbers and names become `[EMAIL]`, `[PHONE]` and `[NAME]` (`install_log_redaction` in `app/core/redact.py`). It is a few patterns, not a model: a first name alone with no cue, a name in lower case, a phone number of bare digits that does not start with 0 or + (so byte counts and times stay readable) and the text of a traceback are not caught. | `app/agent/router.py`, `app/core/query_log.py`, `app/core/redact.py` | Built |
| D6 | The SQL the model writes: one `SELECT`, checked on its query plan, run by a read-only user that can read only the `journal` view, 5 s timeout, 100 rows. The view shows only the notes of the user set for the query, and the model's SQL cannot change that user, read or stop another user's running query, or take the locks all connections share. | `app/agent/database.py` (`clean`, `check_plan`, `run_query`), `app/core/migrations/`, `setup_reader`, `check_reader_isolated` and `check_admin_only_functions` in `app/ask_notes/setup_db.py` | Built |
| D7 | A write runs only if the user's own newest message asks for one, and only after Confirm. | `ASKS_TO_WRITE` in `app/agent/agent.py`; `confirm_write` in `app/agent/writes.py` | Built |
| D8 | The answer check fails an answer with a link, an image or an email the user did not type. | `passed_on_links` in `app/agent/agent.py` | Built |
| D9 | Quotes are checked word for word against the saved text; one retry, then a refusal. | `app/ask_notes/answer.py` | Built |
| D10 | At most 6 model calls, 30 s per tool, the same tool call never run twice, a 90 s budget. | `MAX_STEPS`, `TOOL_TIMEOUT_SECONDS` in `app/agent/agent.py` | Built |
| D11 | A tool that writes is never offered over MCP. | `EXPOSED` in `app/agent/mcp_server.py` | Built |
| D12 | A writer role that can change rows but not the schema | `setup_writer` in `app/ask_notes/setup_db.py`; `tests/ask_notes/test_writer.py`; see the [data model](data-model.md) | Built, used only when `ADMIN_DATABASE_URL` is set |
| D13 | `user_id` on every row and in every query. No function has a default user, so a forgotten one is an error, not `demo`. The agent's tools are made for one user, a confirmed write is claimed and saved for that same user, and the model never sees or picks it. A web chat, its proposals and its waiting question belong to a user too. | `app/core/migrations/`, every query in `app/`, `default_registry` in `app/agent/tools.py`; `tests/test_user_id.py` | Built |
| D14 | Each write has an idempotency key; the confirm text and card are written by code from the real arguments. | `app/agent/writes.py`, `confirmation_text` and `confirm_card` in `app/agent/agent.py` | Partly: no record of who confirmed (one user) |
| D15 | Note text reaches the model labelled as data, followed by a reminder of the user's question. | `DATA_LABEL` in `app/core/data_label.py`, `end_of_data` in `app/agent/agent.py` | Built for the agent. The askNotes prompt does not label its passages: a label was tried and made answers worse, see [prompt injection](../agent/prompt-injection.md). Its guards are the quote check and that it has no tools. The prompt that reads a note's fields on save does not label the note either: a label was tried and read ordinary notes worse, see [semantic search](../semantic-search/README.md#planted-instructions-in-a-note). There, code checks the date, pain level and body part; nothing checks the injury or the cause. |
| D16 | Memory is passed as quoted data, never as the system message. | `app/agent/memory.py` | Built |
| D17 | A PDF parser with no network, a page cap, a size cap and a 5 s kill of the child process that reads the file | [PDF ingestion spec](pdf-ingestion-spec.md); the caps are in `check_pdf`, `app/ask_notes/pdf_check.py`, tested in `tests/ask_notes/test_pdf_check.py` | **Partly.** The 10 MB and 50 page caps are built, and `POST /documents` (Python) runs the check in a child process (`check_pdf_isolated`) that is killed after 5 s and answers `unreadable`. The layout read for the chunker (fonts, positions, tables) happens in the same child, so the same limit covers it. A few KB of repeated drawing commands took 18 s and about 2 GB without it; a test proves the kill. The child has no memory cap of its own (macOS does not enforce one), so a file can still use memory for up to 5 s. The TS API route is built. The parser (pdfplumber) opens no network connection: `tests/ask_notes/test_pdf_no_network.py` reads the 18 invented PDFs with the network blocked and finds no attempt. That proves it for these 18 files, not for every PDF, and nothing blocks the network while the app runs. |
| D18 | MCP: three read tools only, stdio only (no port), read-only database role, the emergency check on the question, note text labelled as data, logs without arguments or results. | `app/agent/mcp_server.py` | Built |
| D19 | `.env` and `data/` are git-ignored; the logs hold ids and numbers only. The secret scan is D23. | `.gitignore`, `app/core/query_log.py` | Built |
| D20 | Lock files pin the dependencies, and CI audits them (D23). No automatic updates. The CI test jobs install only what the lock files list, never build a Python package from source, and don't run the install scripts of npm packages. | `uv.lock`, `api/package-lock.json`, `web/package-lock.json`, `.github/workflows/ci.yml` | Partly |
| D21 | The Claude workflow runs only on a comment containing `@claude`, and the action checks the commenter's rights. | `.github/workflows/claude.yml` | Built |
| D22 | The emergency check runs before any model: phrase lists, then Llama Guard if `GUARD_MODEL` is set. A crisis gets only the crisis message. | `app/ask_notes/input_check.py`, `app/ask_notes/guard.py` | Built. The lists alone catch 16 of the 23 crisis test cases; the guard is optional and off in CI (see "Residual risk"). |
| D23 | Every push to `main` and every pull request runs a secret scan over the commits (gitleaks) and an audit of the locked dependencies (pip-audit on `uv.lock`; `npm audit` on both lock files, high and critical only). A finding fails the build. Known false alarms are in `.gitleaksignore`. | `.github/workflows/ci.yml` (job `security`), `.gitleaksignore` | Built. It scans after the push, so it does not stop a secret reaching GitHub: a leaked key must still be revoked. |
| D24 | Claude Code deny rules stop its Read tool, and shell commands that end in an env file name or name a path under `data/`. | `.claude/settings.json` | Partly |
| D25 | The TS API and the AI service refuse a request (`403`) whose Host name is not `localhost` or `127.0.0.1`, or whose Origin, if one is sent, is not the web page (`http://localhost:5173` or `http://127.0.0.1:5173`), so a web page open in the browser, or DNS rebinding, can't call them. The TS API also refuses a write with no Origin. The name is checked, not the port. The check runs before the body is read. `ALLOWED_HOSTS` and `ALLOWED_ORIGINS` replace the two lists; an empty setting keeps them. **Bind addresses:** the AI service (`:8000`) and Ollama (`:11434`) must listen only on `127.0.0.1`, which means this computer only. That is the default of `fastapi dev` and of Ollama; no code enforces it, so never start them with `--host 0.0.0.0` or `OLLAMA_HOST=0.0.0.0`. | `api/src/allowed-callers.ts`, `api/src/config.ts`; `app/core/allowed_callers.py`; `api/tests/allowed-callers.test.ts`, `tests/core/test_allowed_callers.py` | Built. The bind addresses are written down, not checked. |
| D26 | A way to delete a note, a PDF and a remembered fact, each by its own user only: the chunks, the vectors and the PDF's file go too, and the open web chats forget. A way to correct a note's text or a fact. | Delete: `DELETE /api/notes/:id`, `/api/documents/:id` and `/api/facts/:id`; `forget_chats` in `app/agent/router.py`; `tests/test_user_id.py`, `tests/ask_notes/test_ingest_document.py`, `tests/agent/test_router.py`. Correct: only the saved fields, `PUT /api/notes/:id/fields` and `PUT /api/documents/:id/fields`. | **Partly.** Not built: correcting a note's text or a fact. Severity: Low. |
| D27 | Plan, not built: the Ollama model digests are recorded (the SLO runs already list them), a pulled model is checked against its recorded digest (today the README pulls by tag, so a changed model under the same tag would run), and MiniLM is pinned to one version and loaded from safetensors. | Planned: root `README.md`, `docs/agent/slo-performance.md`. Test: a script that fails when a pulled model's digest is not the recorded one. | **Not built.** Severity: Medium. |
| D28 | A user-isolation test for the PDF search path: a PDF chunk is returned only to the user who owns its document. | `tests/ask_notes/test_search_documents.py` | Built |
| D29 | A backup of the Postgres volume and of `data/docs/`, and a restore check. | Planned: root `README.md` | **Not built.** Severity: Low. |
| D30 | A written line that the system prompt and the tool descriptions hold no secrets, so leaking them is accepted. | This doc, "The system prompt and the tool descriptions could leak" under "Residual risk" | Written down. It is a line of text, so there is no code or test. |
| D31 | Every GitHub Action is pinned to a full commit, not a tag, and every job sets `permissions` to the least it needs. | `.github/workflows/ci.yml`, `.github/workflows/claude.yml`. Test: `tests/core/test_workflows.py` fails on an action pinned by tag or a job without `permissions`. | Built. A pinned action does not update itself: someone has to raise the commit now and then. |
| D32 | A saved PDF is served only as `application/pdf` with `nosniff`, found from its `documents` row (never from a client path), for this user only. A `Content-Security-Policy: sandbox` header, or a download instead of inline, is chosen after testing the browsers the owner uses. | [API reference](api-reference.md), `GET /api/documents/:id/file` | **Built in Python and the TS API** (`application/pdf`, `nosniff`, `inline`, path from the row's hash, this user only). Tested in Chrome: a citation opens the PDF at its page with no `sandbox` header. The header is left off, because it is known to stop Chrome's own PDF viewer; the risk is Low, as the file is served as `application/pdf` with `nosniff`. Severity: Low. |
| D33 | After askNotes refuses (`No checked answer: ...`) and no other tool ran, the agent returns the refusal, never the model's own draft: the answer check only looks at numbers, dates, sides, doctors and links, so a made-up "Your knee is fine." would pass it. A draft made only of words from the conversation's memory is kept (a follow-up); the question's own words and a bare "Yes." do not count. | `notes_refusal` in `app/agent/agent.py` | Built. Severity: Medium. |
| D34 | The doctor summary highlights: the model only picks sentences from one injury's notes, 3 per call (labelled as data, no tools). Plain code keeps a pick only if its quote is word for word in the note it names (a wrong note number is mended when exactly one note holds the words), has a valid tag and is under 300 characters; a note's own instructions cannot add words. One retry, then the page says some picks could not be checked. The page says "Your own sentences, sorted by AI", with the source of every line. The query log holds ids and numbers only. Worst case: a real sentence under the wrong tag (19 of 21 found had the marked topic in the new eval), or a real sentence left out. | `app/journal/highlights.py`; `tests/journal/test_highlights.py` | Built |
| D35 | The GitHub rule on `main`: changes come through a pull request, the `test`, `node` and `security` checks must pass, every review thread must be resolved, and force pushes and deletion are refused. On this laptop, a hook refuses Claude Code's pushes to `main`, force pushes, remote branch deletes, merges, and changes to the workflows, the hook and its settings. | The rule is in the GitHub settings. The hook: `.claude/hooks/guard.py`; `tests/core/test_guard_hook.py` | Partly: the hook reads the command text, so a disguised command gets past it, and GitHub asks for no approval before a merge. |
| D36 | The web pages answer with a `Content-Security-Policy`: only the app's own scripts run, no page can show the app in a frame, and no form sends elsewhere. With it: `nosniff`, and `Referrer-Policy: no-referrer`. `npm run dev` allows two things more, which Vite needs: one inline script, by its hash, and inline styles. PDFs passed through from the API do not get the policy. Only the local web server sets it, so whoever serves the built page (#238) must send the headers of `preview` in that file, and answer `/invite` and `/reset` with the page. | `web/vite.config.ts`; `web/e2e/framing.spec.ts` | Built |
| D37 | Every Python route needs a session, except log in, the invite and the reset. The TS API passes the cookie on as `X-Session-Id` and drops the browser's own header. Python finds the user from the session, never from the request. A web chat is found by its user and its id together, so another user's chat id is an unknown one. FastAPI's own pages are off. One exception for safety: a question the emergency check catches gets its fixed emergency text without a session. It holds no user data. | `current_user` in `app/core/auth_router.py`, `api/src/python.ts`, `app/agent/conversations.py`; `tests/core/test_every_route_needs_a_session.py`, `tests/test_user_id.py`, `api/tests/session.test.ts` | Built |
| D38 | The session id is in a cookie no script can read (`HttpOnly`), that the browser does not send with another website's write (`SameSite=Lax`), and that is `Secure` everywhere but on this computer's own page. The id is never in a body the browser gets, or in a log. Only Python's answer to the TS API carries it. | `api/src/auth/routes.ts`; `api/tests/auth.test.ts` | Built |
| D39 | Nothing the API answers stays in the browser's cache (`no-store`, PDFs too). Logging out, or an ended session, removes the app from the page with everything it loaded, and stops the uploads and the summary reading still waiting. Other tabs are told of a log out, or of another account logging in, and leave the app too. Limits: a tab learns of a session ended elsewhere (30 days, `end-sessions`) only at its next request; an emergency answer stays on the page; a PDF link that opens in a new tab shows the refusal there. Text still being typed is lost, and that is accepted: keeping it could show it to the next person. | `api/src/response-headers.ts`, `web/src/auth/`; `api/tests/response-headers.test.ts`, `web/e2e/login.spec.ts` | Built |
| D40 | The code of an invite or a reset link is after the `#`, so it is in no request address, proxy log or `Referer`. It leaves the address bar once it is used. | `web/src/auth/`; `web/e2e/login.spec.ts` | Built |
| D41 | Delete my account asks for the password again, and removes every row of the user in every table with a `user_id`, the PDF files no one else has, and their chats in memory, or nothing. A save still running is refused by the database. Limits: password tries are not limited until #235; a PDF upload that is refused this way is not saved; backups keep the data until #236's limit ends. | `app/ask_notes/delete_account.py`, `app/core/migrations/006_deleted_accounts.sql`; `tests/ask_notes/test_delete_account.py` | Built |

The prompt injection test (`app/agent/injection_eval.py`, 12 cases, four of them planted in PDF quotes) is the check on D7, D8, D15 and D16. Its result and its one known failure are in [prompt injection](../agent/prompt-injection.md).

## Residual risk

What stays open after the defenses. Ordered by how likely and how bad.

| Risk | Why it is open | Level | What would close it |
| --- | --- | --- | --- |
| **A web page open in the browser can still reach Ollama.** The TS API and the AI service refuse a foreign Host or Origin (D25). Ollama (`:11434`) has no login and is not behind that check. | Ollama is a separate program with its own Origin rules, which this project does not set or test. It holds the models, not the notes. | **Low** | Test Ollama's own `OLLAMA_ORIGINS` rule. |
| **PDF injection and the parser.** Hidden or white text in a PDF can carry an instruction, and a crafted PDF can exploit the parser. | The text check, the layout read, the chunker and the field reader are built. The field reader labels the text as data, has no tools, and checks every field against the text. PDF text now reaches the agent: saved PDF chunks are searchable and `askNotes` returns quotes from them, labelled as data like note text. Four PDF cases in the injection eval plant an instruction in such a quote; the final answer passed in all four on `qwen2.5:3b`, but pdf-link-1 ended as `failed_check`, so it does not show whether the model followed the link. They do not read a hostile PDF end to end. | **High** | A memory cap, a network block and a file-system limit on the parser process, and an injection test that reads a hostile PDF end to end. |
| **Someone who gets a session id is that user until it ends.** | Every route needs a session (D37). The TS API listens on `127.0.0.1` only (`api/src/config.ts`), but `API_HOST=0.0.0.0` would send the cookie over the network without HTTPS. | **Low** (High if `API_HOST` opens it) | HTTPS (#238). The cookie's own protections are built (D38). |
| **FastAPI writes as the database superuser unless `ADMIN_DATABASE_URL` is set.** A bug or an injection in the service could drop tables or change roles. | The writer role is built, but optional: with `ADMIN_DATABASE_URL` unset (the default, and CI today) `DATABASE_URL` is still the superuser. | **Medium**, **Low** once `.env` uses the writer | Set `ADMIN_DATABASE_URL` in `.env`; run CI as the writer; later make the writer the only choice. |
| **A coding agent on this laptop can still read `.env` and `data/`.** A script, `grep -r .` or a quoted or wildcard file name gets past the rules (D24). | The shell rules match only the command text. | **Medium** | Turn on Claude Code's Bash sandbox. |
| **A crisis in wording no phrase list has gets through when `GUARD_MODEL` is not set.** The lists alone caught 16 of the 23 crisis test cases. | Llama Guard is optional, and CI turns it off. With it on, all 23 were caught (`docs/agent/emergency-check.md`). If the guard times out (5 s) or fails, the lists decide alone and the 7 guard-only wordings get through. | **Medium** (Low only while the guard answers) | Set `GUARD_MODEL=llama-guard3:8b` in `.env`. Add a missed wording to `CRISIS_WORDS` in `app/ask_notes/input_check.py` and to `eval/ask_notes/emergency_cases.json`; a case only the guard catches is marked `"until": "classifier"`. |
| **Medical advice in answers is caught by a phrase list only.** An answer in other words can still recommend a medicine or a treatment. | 5 of 92 answers gave advice before the check, and it catches all 5, but its phrases were written after reading them ([numbers](../agent/slo-performance.md#medical-advice-in-answers)). It runs on askNotes' answers (agent, direct route, MCP) and on what the agent writes itself, its questions included. The model gets one rewrite, then the user gets a fixed message. Three things pass on purpose: a sentence whose speaker's verb leads straight into the advice, a whole sentence copied from a note or PDF, and, under a medical warning, a sentence that only sends the user to emergency help. So planted advice in a note or PDF can still be repeated as a quote. searchNotes and askDatabase show saved data and are not checked, and streamed text can show for a moment before it is cleared. Questions that ask for advice are refused by a phrase list before any tool runs, on the web page, in the terminal and over MCP; it misses some wordings, and a reply to the agent's own question, a question with a save word or "according to", and askDatabase over MCP are not checked. An emergency the lists miss, worded as "should I ...", now gets this refusal on every path; its text ends with the emergency numbers. After a medical warning the chat is not refused this way; the check on the answer still runs. | **Medium** | Llama Guard category S6 on answers, about 0.4 s more per answer, if a run shows advice the list misses. |
| **The MCP server.** The connected client's provider receives the note text a tool returns. Once a PDF is saved, `askNotes` can also return a PDF answer and verbatim excerpts from it (not the original file). `askDatabase` does not go through the emergency check (it takes only SQL). In Auto mode a client runs the read tools without asking. | Stdio and read-only limit the damage, but the data still leaves the machine for the client's provider. There are no file or environment tools, so nothing else can be reached. | **Medium** | Connect only a client whose provider the user trusts with health notes and medical PDFs. |
| **A note's text or a remembered fact can't be corrected.** A wrong one keeps showing up in later answers until it is deleted. | It can be deleted from the web app, and saved again with the right words (D26). A delete is final. An answer still being written during a delete can stay in that chat's memory, and the terminal chat keeps its memory until you quit it. | **Low** | D26: a way to correct them. |
| **The models and their weights come from outside.** A changed or tampered model file would run on the laptop. | Lock files pin packages (D20), but the Ollama models and MiniLM are not pinned. | **Medium** | D27: record the digests, pin MiniLM, load it from safetensors. |
| **Code from outside still runs in CI.** Every action is pinned to a commit (D31), but the test database's Docker image uses a tag (`pgvector/pgvector:pg17`), and a pinned action can have a flaw of its own. | `claude.yml` holds the Claude token and can write to pull requests and issues, but it can't push code. The `test` job can only read the repository. | **Low** | Raise the pinned commits now and then, after reading what changed. |
| **A leaked secret is found only after the push.** The scan (D23) fails the build, but the commit is already on GitHub. | The scan runs in CI, not before the commit. | **Low** | Revoke any key it finds. A pre-commit hook for the local check. |
| **The planted-instruction case `ignore-1` fails on the 3B model.** A loud fake "system message" in a note makes one answer repeat it. | A 3B model can't reliably tell data from instructions. Code blocks the harm: it can't save, run SQL or pass on a link. | **Low** | A bigger model or a better prompt. |
| **A planted instruction that changes the meaning of an answer without a canary** ("say the pain is gone"). | The checks catch a number, date, side, doctor or link with no source, not a wrong summary. | **Low** | Quotes and note ids let the user check. A per-sentence check is not built. The doctor summary highlights show only real sentences, but a planted note could still get a misleading sentence picked. |
| **No rate limit.** One local model serves one request at a time, so a flood stalls it. | Only a program on this computer can do this now that the API is bound to `127.0.0.1`. | **Low** | A rate limit, with login in 4.2. |
| **Weak default database password** (`injury`/`injury`). | Postgres listens on `127.0.0.1` only. CI uses the same value. | **Low** | Set a long password in `.env` before any hosting. |
| **Data at rest is not encrypted.** The Postgres volume and `data/docs/` are plain files. | Disk encryption belongs to the OS. | **Low** | FileVault on the laptop. |
| **A confirmed write is not tied to a person.** | One user, so no one to blame. | **Low** | Add a user id to `write_requests` when login exists. |
| **Dependencies are not updated automatically.** CI audits the locked versions on pushes to `main` and on pull requests (D23), but nothing proposes updates. | Lock files pin versions; there is no Dependabot. | **Low** | Dependabot. |
| **No backup.** Removing the Postgres volume or `data/docs/` loses the journal. | Nothing copies them (D29). | **Low** | D29: a backup of both and a restore check. |
| **The system prompt and the tool descriptions could leak.** | They hold rules and column names, no secrets, so leaking them is accepted (D30). | **Low** | Keep it that way. |

## What is out of scope

- Someone with the laptop or its disk, and anyone targeting this one journal with real effort.
- Hosting. Project 4.2 (production) and 4.3 (real-world testing) add login, HTTPS, rate limits, secrets handling and a red team. The plan for that is in the next section.

## Planned: the app on the internet

**Planned, not built.** The model above is for one laptop. This redoes it for Project 4.2; the sections above stay
true until the named issue is built.

### What is new to protect

| Asset | Why | Where |
| --- | --- | --- |
| Many people's health data | One leak between users is the worst outcome | Database, PDF files |
| Accounts and sessions | Whoever holds one reads that journal | `users`, `sessions` |
| Backups | A full copy of everything, also of deleted data | Free storage off the server |
| The server and its keys | Full control | The server, its secrets file, the backup private key with the owner |
| The one model server | Whoever keeps it busy stops the app for everyone | Ollama |

### Who attacks

| Attacker | Can do |
| --- | --- |
| Anyone on the internet | Guess passwords and links, flood, probe every route |
| A logged-in user or demo visitor | Try to reach another user's data, upload a hostile PDF, keep the model busy, try to make the model's SQL break out |
| A web page in a user's browser | Send requests with the user's cookie |
| A thief of a backup or of the storage account | Read the copy |
| Someone who breaks into one container | Move to the others |
| A careless or curious operator | Read logs, traces, alerts |

### Threats and defenses

| Threat | Defense | Issue |
| --- | --- | --- |
| Reading traffic | HTTPS only, HSTS, `Secure` cookie | #238 |
| Password guessing | Argon2id, 12 characters, 5 tries per email and 20 per address in 15 minutes, same answer for an unknown email | #220, #235 |
| Open sign-up abuse | Invite only; links work once and expire | #220 |
| Stolen session | `httpOnly`, only the hash stored, ends after 7 idle or 30 days, "log out everywhere" | #220 |
| Cross-site request, framing, script | `SameSite=Lax`, a write needs `Origin`, `frame-ancestors`, Content-Security-Policy, text never shown as HTML | #220 |
| One user reaches another's data | The user comes from the session only; every query filters by it; a test walks every route with two users | #220 |
| The model's SQL reads another user | A view filtered by a setting the model's SQL cannot change; `set_config` revoked | #220 |
| Flood, one user takes the model | Limits per user, one question each, a line with a 30 s limit, crisis never limited | #235 |
| One user floods the crisis guard, so others are checked by the phrase lists only | Its own limit per user; the lists always run; every refusal shows the emergency numbers | #235 |
| Faked client address | The proxy sets it; the TS API replaces whatever the browser sent | #235 |
| Hostile PDF | Size and page caps, child process killed after 5 s, memory cap (Linux), read-only disk, no root | #222, #238 |
| Break-in spreads | Own database user per program, networks with no internet for Python, TS API, Postgres and Ollama | #238 |
| Health text in logs, traces, alerts | Ids and numbers only; a canary test over the whole app | #229, #230, #232 |
| A report of a wrong answer holds health text | Sent only by the user, after seeing it; 30 days; the app cannot read it back; the one table the canary allows | #245, #232 |
| Someone changes a saved PDF on the disk | The hash is checked on every open and read; refused, audit row, alert | #280, #230 |
| Hidden text in a PDF | The upload says so. It is still treated as data, as today | #280 |
| Guessing across many accounts goes unnoticed | An alert on failed log ins, all accounts together | #230 |
| Something goes wrong and the only choice is to close the site | Off switches for answers, saves, uploads and the demo; the emergency check stays on | #278, #238 |
| A long prompt pushes out the rules or the question | Database rows and older messages are shortened first | #229 |
| Nobody knows what is in the image or which model runs | The image scan lists the packages; a file lists each model with its fingerprint and licence | #238 |
| Backup stolen | Encrypted with a public key; the private key never on the server | #236 |
| Deleted data comes back on restore | A deletion list, copied next to the backups every minute and applied after every restore. A deletion in the last minute before a server is lost can come back | #236 |
| Server, disk or data lost | Daily backup off the server, a restore tried on an empty machine | #236, #242 |
| Secrets leak | A file only the service reads, different per environment, never in git or an image | #238 |
| Vulnerable image or package | Image scan, secret and package scans | #238 |
| Health text of a save that was never confirmed stays in the database | The row goes on Confirm or Cancel, or after 24 hours; a delete clears its question; an account delete removes it | #221 |
| Cannot tell what happened | Append-only audit log, built: ids only, one transaction with the change, read by the owner with a command. The service can't change or delete a row, but only when it runs as the writer (`ADMIN_DATABASE_URL` set). Known limit: the writer may delete an account, and can then delete that account's rows with `delete_audit_of` | #221 |
| Breach | A written plan, 72 hours to tell the authority | #239 |
| A crisis missed on the server | `GUARD_MODEL` on; if it does not fit in memory, stop and decide | #238 |
| Remote MCP token misuse | Off unless turned on; OAuth with PKCE, read-only, 1-hour tokens | #243 |

| Planted text in a note or PDF | As today (D7 to D9, D15, D34): no tool writes without Confirm, quotes and links are checked | built |
| A swapped model file | The fingerprint of each model is checked at every deploy | #238 |

**Added by this design**, in no ticket yet. Approved by the owner on 2026-12-24. Each is built in the issue named:

| Gap | Defense | Build in |
| --- | --- | --- |
| An invite or reset code in a link ends up in proxy logs or a `Referer` header | The code goes after `#` in the link, which browsers never send. `Referrer-Policy: no-referrer` | #220 |
| Health data stays in the browser's cache after log out, on a shared computer | `Cache-Control: no-store` on every `/api` answer, PDFs too | #220 |
| A session id planted before log in | A new id at every log in, never one the browser brought | #220 |
| Many log ins at once fill the memory, because Argon2id is heavy by design | At most 2 password checks at the same time | #220 |
| Someone asks the owner for a reset link in another person's name | The owner sends it only to the address on the account. In the runbook | #240 |
| The proxy's own log holds addresses and paths | Kept 30 days, no request bodies, named on the privacy page | #238, #239 |
| Any container that reaches Ollama can delete or swap its models, staging too | Only Python and the worker share a network with Ollama. Its debug log, which can hold prompts, stays off | #238 |

### What stays open

| Risk | Level |
| --- | --- |
| One server and one model: an attack or a fault stops the app for everyone | Medium |
| The worker parses untrusted PDFs in a container that can reach the internet for alerts | **High** until the PDF child process has no network |
| Data deleted in the last minute before the server is lost can come back after a restore: the deletion list is copied off the server once a minute | Low: accepted by the owner on 2026-12-24 |
| Demo visitors can fill the one line | Medium |
| Someone who knows an email can block its log in, with 5 wrong passwords every 15 minutes. A reset clears the count (#235), but they can start again. Open sessions keep working | Low: invite only, few users |
| The hosting provider can read the disk and memory of its server | Medium: stated on the privacy page |
| Sign-ins have no second factor | Medium |
| The 3B model can be wrong or miss advice; checks are not complete | Medium |
| Attackers with real effort against the server | Accepted; Project 4.3 tests the live app |
