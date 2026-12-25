# API reference

Every endpoint of the app, on both hops, with its request, its answer and its errors. Written by hand
from the route code (`api/src/*/routes.ts`, `api/src/*/schemas.ts`, `app/*/router.py`, `app/api.py`) and
the [system design](system-design.md).

## Overview

```mermaid
flowchart LR
    W[Web page] --> T[TS API]
    T --> P[AI service]
    P --> D[(Postgres)]
    P --> O[Ollama]
```

- **Web page** (React, `:5173`): calls only the TS API. In development, Vite passes `/api` to `:3000`.
- **TS API** (Express + Zod, `:3000`): the only entry the page uses. It checks every request, and every answer from Python, against a Zod schema.
- **AI service** (FastAPI, `:8000`): does the work. It checks every request again with Pydantic.
- **All bodies are JSON**, except the agent stream (Server-Sent Events), the PDF upload (multipart) and the saved PDF file.
- **Every endpoint needs a session.** The TS API reads the cookie `session` and sends its value to Python as `X-Session-Id`; an `X-Session-Id` header from the browser is never passed on. Python looks the session up and works on that user's data only. Without a session, or with an ended one, Python answers `401` with `detail` `{"code": "no_session", "message": ...}`, and the TS API `401` with `{"error": "You are not logged in. Log in and try again.", "code": "no_session"}`. On the agent stream it comes instead of the stream, not as an event, unless the question is an emergency (see that route). The exceptions are log in, the invite and the reset link, on both hops. On any page, `no_session` leads to log in.
- **Other websites may not call.** Both services answer `403` to a request whose Host name is not `localhost` or `127.0.0.1`, or that sends an Origin other than `http://localhost:5173` or `http://127.0.0.1:5173`. The TS API also refuses a write (anything but `GET`, `HEAD` and `OPTIONS`) with no Origin at all; a read without one is served. `ALLOWED_HOSTS` and `ALLOWED_ORIGINS` change the lists (README, "Who may call the app").
- **Every answer of the TS API** has `Cache-Control: no-store`, `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`, also a refusal, the answer stream and a PDF. It sends no CORS headers.
- **Same limits on both hops.** Text limits are written twice, in Zod and in Pydantic, and `api/tests/python-contract.test.ts` checks they match. The TS API rejects first, so Python's errors rarely reach the page.
- **Every call to Python has a time limit**, except the agent stream (see "Known gaps"). When it runs out, the TS API answers `504` with `{"error": ...}`, and the page shows the text. The limits are in `api/src/config.ts`: 30 s for reads, field fixes and deletes, 90 s for the highlights, 120 s for a PDF upload, 130 s for the Journal's text search, 180 s for saving a note and for Confirm.

## The TS API (what the page calls)

| Method and path | What it does | Calls in Python |
| --- | --- | --- |
| `POST /api/auth/login`, `/logout`, `/logout-all`, `/invite`, `/reset`, and `GET /api/auth/me` | [Accounts](#accounts-apiauth) | The same path without `/api` |
| `POST /api/agent/stream` | Ask the agent a question; the steps stream back | `POST /agent/stream` |
| `POST /api/agent/confirm` | Confirm or cancel a write the agent proposed | `POST /agent/confirm` |
| `GET /api/facts` | The facts the agent remembers | `GET /facts` |
| `DELETE /api/facts/:id` | Delete a remembered fact for good | `DELETE /facts/{fact_id}` |
| `POST /api/notes` | Save a new note | `POST /notes` |
| `GET /api/notes/:id` | One full note, to show a citation | `GET /notes/{note_id}` |
| `PUT /api/notes/:id/fields` | Correct a note's extracted fields | `PUT /notes/{note_id}/fields` |
| `DELETE /api/notes/:id` | Delete a note for good | `DELETE /notes/{note_id}` |
| `POST /api/journal` | The notes, filtered, or matching a text | `POST /journal` |
| `GET /api/journal/body-parts` | The body parts in the notes, for the dropdown | `GET /journal/body-parts` |
| `GET /api/journal/timeline` | Pain over time per body part | `GET /journal/timeline` |
| `GET /api/journal/summary` | The doctor summary: each injury's notes and PDFs, by plain code | `GET /journal/summary` |
| `POST /api/journal/summary/highlights` | Sentences of one injury by topic, quoted from 3 of its notes by the model, on demand | `POST /journal/summary/highlights` |
| `POST /api/documents` | Upload a PDF; it is read, and the fields come back or the PDF is refused | `POST /documents` |
| `GET /api/documents` | List the saved documents with their fields | `GET /documents` |
| `PUT /api/documents/:id/fields` | Correct a document's extracted fields | `PUT /documents/{document_id}/fields` |
| `GET /api/documents/:id/file` | The saved PDF, to open at a cited page | `GET /documents/{document_id}/file` |
| `DELETE /api/documents/:id` | Delete a saved PDF for good | `DELETE /documents/{document_id}` |

### Accounts: `/api/auth/...`

| Route | Request | Success | Refused |
| --- | --- | --- | --- |
| `POST /api/auth/login` | `{email, password}` | `204` and the cookie | `401` `bad_login` (the same for an unknown email) |
| `POST /api/auth/invite` | `{code, email, password}` | `204` and the cookie: the new account is logged in | `400` `bad_link`, `409` `email_in_use`, `422` `weak_password`, `400` with no code for an email that can't be one |
| `POST /api/auth/reset` | `{code, password}` | `204`, no cookie: log in with the new password | `400` `bad_link`, `422` `weak_password` |
| `POST /api/auth/logout`, `/api/auth/logout-all` | none | `204`, and the cookie is cleared | `401` `no_session` |
| `GET /api/auth/me` | none | `200` `{email}` | `401` `no_session` |
| `POST /api/account/delete` | `{password}` | `204`, the cookie is cleared, and the account and everything it saved are gone | `403` `wrong_password`, `503` `file_not_deleted` (nothing was deleted), `401` `no_session` |

- **A refusal** is `{"error": <text for the user>, "code": ...}`. A body that fails the schema is a `400` that never repeats what was sent.
- **The cookie** is `session`: `HttpOnly`, `SameSite=Lax`, `Path=/`, 30 days, and `Secure`. Only a page on `http://localhost` or `http://127.0.0.1` gets it without `Secure`, because Safari would not keep it. So an `ALLOWED_ORIGINS` with another `http://` address can't log in: use HTTPS there.
- **The session id is only in the cookie**, never in a body or a log. Every log in makes a new one.
- **Log out clears the cookie only after Python ended the session.** If that fails, the page says you are still logged in, or that you may be when the connection was lost.

### `POST /api/agent/stream`

**Request**

| Field | Type | Rules |
| --- | --- | --- |
| `conversation_id` | string | A UUID. The page makes one per conversation. |
| `question` | string | 1 to 2,000 characters after trimming, no NUL character. |

**Success:** `200`, `Content-Type: text/event-stream`. One `data: {json}` line per event, in this order:

| Event `type` | When | Fields |
| --- | --- | --- |
| `emergency` | First, if the question has a medical emergency word | `level` (`crisis` or `medical`), `message` |
| `route` | The router's choice, before anything runs | `route` (`searchNotes`, `askNotes`, `agent`, `code`), `reason`, `seconds` |
| `model_call` | Each call to the model | `n`, `seconds`, `tools`, optional `empty` |
| `found` | After a search for notes, before the answer is written | `items`: each a note (`kind` `note`, `note_id`, `date`, `body_part`) or a PDF page (`kind` `pdf`, `document_id`, `page`, `title`, `date`). Never any text |
| `tool` | Each tool run | `tool`, `arguments`, `result` (cut at a set length), `status` (`ran`, `repeated`, `timed_out`, `error`), `seconds` |
| `text` | The answer as it is written, not checked yet | `text` (append to what came before) |
| `reset` | The text sent so far was not the answer | none: clear it |
| `check` | The answer check's verdict | `round`, `problems` (empty = passed) |
| `done` | Last event of a run | see below |
| `error` | Last event when the run failed | `message` |

The `done` event:

- `answer`: the checked answer. It replaces any `text` shown before.
- `stop_reason`: `answered`, `max_steps`, `time_budget`, `empty_reply`, `needs_confirmation`, `needs_clarification` or `failed_check`.
- `model_calls`, `seconds`.
- `pending`: null, or the write waiting for the user: `key` (UUID), `tool`, `arguments`, and `card` (`title`, `text`, `action`, written by code from the checked arguments).
- `citations`: each `note_id`, `chunk_id`, `start`, `end` and `quote`. Empty unless the answer was `answered`. A citation is either this note shape, unchanged, or a PDF shape (see "Citations from a PDF" below).
- `emergency`: null, or the `level` and `message` shown above the answer.

**Errors**

| Status | Body | When |
| --- | --- | --- |
| `400` | `{"error": "Invalid question.", "issues": [...]}` | The request fails the schema. |
| `200`, then an `error` event | `"The AI service sent something unexpected."` | Python sent an event the schema does not know. The stream stops. |
| `200`, then an `error` event | `"Connection to the AI service was lost."` | Python can't be reached or the connection broke. |
| `200`, then an `error` event | Python's message | The database can't be reached, Ollama is down or too slow, a model is not installed, or the run failed (`"The agent failed. Try again."`). |

- **An emergency is answered even when the session can't be used** (none, ended, or the database is down). A crisis gets only the crisis message. A medical emergency gets the warning, then an `error` event with the reason. Nothing is read or saved. Without a session only the phrase lists check the question; with the database down the crisis guard does too.
- Once the stream has started, the status is already `200`, so errors arrive as an `error` event, never as a status code.
- If the page closes or Stop is pressed, the TS API stops reading. The Python run still finishes in the background, bounded by the agent's own limits, but its reply is not kept in the chat memory and it leaves no Confirm card.

### `POST /api/agent/confirm`

**Request**

| Field | Type | Rules |
| --- | --- | --- |
| `conversation_id` | string | A UUID. |
| `key` | string | A UUID: the `pending.key` from the `done` event. |
| `decision` | string | `confirm` or `cancel`. |

Only the key is sent, never the write's arguments: the server keeps the proposal in the database, so what is saved is exactly what the card showed, also after a restart. A proposal ends after 24 hours.

**Success:** `200`, `{"message": "...", "outcome": "...", "details": "..."}`.

| `outcome` | Meaning |
| --- | --- |
| `ran` | This call did the write. |
| `replayed` | An earlier call with the same key did it. Nothing was saved twice. |
| `still_running` | A call with the same key is still running. Confirm again to check on it. |
| `cancelled` | The user pressed Cancel. Nothing was saved by this call. |
| `left_pending` | Cancel was pressed while a Confirm for the same key was still at work: the write is not stopped and can still save. |
| `refused` | The query can't run (for example a column that does not exist). Retrying won't help. |

`details` is there only for a confirmed query: the SQL and its rows.

**Errors**

| Status | Body | When |
| --- | --- | --- |
| `400` | `{"error": "Invalid confirmation.", "issues": [...]}` | The request fails the schema. |
| `404` | `{"error": "This card has expired or was already handled. Ask again."}` | No proposal with this key in this conversation for this user (already decided, or older than 24 hours). |
| `503` | `{"error": "Saving failed (...). Try again: it can't save twice."}` | The write failed and nothing was saved. Confirm again retries the same key. **Rare case:** if the write fails and the database also fails while its claim is being released, the claim stays `running`. After the database is back, Confirm returns `still_running` until the claim is stale (300 s), and only then runs the write again. |
| `504` | `{"error": "This may still have been saved. Check your journal before you try again."}` | A Confirm took longer than 180 s. Python may still finish it, and then it forgets the key: a second Confirm gets the `404` above although the note was saved. The page shows "Not sure", not "Failed", and hides Cancel, because the save may still finish. It stays "Not sure" if a second Confirm fails. This text is for a note. The API gets only the key, so the page uses its own text for a fact (not shown in the Journal: ask again, it is not saved twice) and for a query (it saves nothing: "Failed", ask again). A Cancel gets the general `504` text. |
| `502` | `{"error": "The AI service sent something unexpected."}` | Python answered with another status or an unknown body. |
| `502` | `{"error": "The AI service is not available."}` | Python can't be reached. |

### `GET /api/facts`

**Request:** none. **Success:** `200`, `{"facts": [{"id": 4, "text": "..."}]}`, oldest first, this user's only.

**Errors:** `503` with Python's message when the database can't be reached. `502` `{"error": "The AI service is not available."}` when Python fails in another way or can't be reached.

### `DELETE /api/facts/:id`

**Request:** `id` in the path, a whole number of at least 1. No body.

**What it does:** deletes the fact for good, so it is never recalled again. There is no undo. Then every open web chat of this user forgets its memory, because it could still repeat the fact.

**Success:** `204`, no body.

**Errors:** `400` `{"error": "Invalid fact id."}`. `404` `{"error": "Fact not found."}` when there is no such fact for this user, or it is already deleted: no chat is cleared. `503` with Python's message when the database can't be reached. `502` `{"error": "Deleting this fact failed. Try again."}`.

### `POST /api/notes`

**Request:** `{"text": "..."}`. 1 to 20,000 characters, at least one character that is not a space, no NUL. Sent as typed (not trimmed), so the same text always gives the same note. Unknown fields are rejected.

**Success:** `200`, `{"note_id": 42, "chunks": 3, "created": true}`. `created` is false when the same note was already saved with chunks for the current embedding model: saving twice changes nothing. If the embedding model has changed, saving an existing note adds chunks for the new model and returns `created: true`, so `created` does not by itself mean the note text was new.

**Errors**

| Status | Body | When |
| --- | --- | --- |
| `400` | `{"error": "Invalid note.", "issues": [...]}` | The request fails the schema. |
| `503` | `{"error": "..."}`, Python's message | The database can't be reached, or Ollama is down or too slow. |
| `504` | `{"error": "Saving this note took too long. It may still finish. You can try again: the same note is not saved twice."}` | It took longer than 180 s. |
| `502` | `{"error": "Saving failed. Try again in a moment."}` | Python failed or can't be reached. |

### `GET /api/notes/:id`

**Request:** `id` in the path, a whole number of at least 1.

**Success:** `200`, `{"id": 42, "text": "...", "body_part": "left knee", "severity": 4, "note_date": "2022-04-03"}`. The three fields can be null.

**Errors**

| Status | Body | When |
| --- | --- | --- |
| `400` | `{"error": "Invalid note id."}` | The id is not a whole number of at least 1. |
| `404` | `{"error": "Note not found."}` | No such note for this user. Another user's note also gives 404, not 403, so its existence is not revealed. |
| `503` | `{"error": "..."}`, Python's message | The database can't be reached. |
| `502` | `{"error": "The notes service is not available."}` | Python failed or can't be reached. |

### `PUT /api/notes/:id/fields`

**Request:** all three fields are required, and null means unknown (a missing field would clear it, so leaving one out is an error).

| Field | Type | Rules |
| --- | --- | --- |
| `body_part` | string or null | Up to 100 characters, no NUL. Only spaces counts as null. |
| `severity` | number or null | A whole number from 1 to 10. |
| `note_date` | string or null | A real date as `YYYY-MM-DD` (`2026-02-30` is refused). |

**Success:** `200`, the corrected note, in the same shape as `GET /api/notes/:id`.

**Errors**

| Status | Body | When |
| --- | --- | --- |
| `400` | `{"error": "Invalid note id or fields."}` | The id or the body fails the schema. |
| `404` | `{"error": "Note not found."}` | No such note for this user. |
| `503` | `{"error": "..."}`, Python's message | The database can't be reached. |
| `502` | `{"error": "The notes service is not available."}` | Python failed or can't be reached. |

### `DELETE /api/notes/:id`

**Request:** `id` in the path, a whole number of at least 1. No body.

**What it does:** deletes the note and its chunks for good. There is no undo. Then every open web chat of this user forgets its memory, as after a PDF's delete. Facts the agent remembered are not linked to a note, so they stay.

**Success:** `204`, no body.

**Errors**

| Status | Body | When |
| --- | --- | --- |
| `400` | `{"error": "Invalid note id."}` | The id is not a whole number of at least 1. |
| `404` | `{"error": "Note not found."}` | No such note for this user, or it is already deleted. No chat is cleared. |
| `503` | `{"error": "..."}`, Python's message | The database can't be reached. |
| `502` | `{"error": "Deleting this note failed. Try again."}` | Python failed or can't be reached. |

### `POST /api/journal`

**Request:** every field is optional.

| Field | Type | Rules |
| --- | --- | --- |
| `query` | string | Up to 1,000 characters, no NUL. Empty or only spaces counts as no text. |
| `filters.body_part` | string | 1 to 200 characters, no NUL. Matches any part of the saved body part. |
| `filters.min_severity` | number | A whole number from 1 to 10. |
| `filters.date_from`, `filters.date_to` | string | Real dates as `YYYY-MM-DD`. |

**Success:** `200`, a list of notes: `id`, `text`, `body_part`, `severity`, `note_date`, `score`.

- Without text: the filtered notes, newest first, and `score` is null.
- With text: the matching notes, best first, from the best search (BM25 and vector, then MiniLM). `score` is MiniLM's score, which is not a 0 to 1 number. Unrelated notes are hidden. No chat model runs.

**Errors**

| Status | Body | When |
| --- | --- | --- |
| `400` | `{"error": "Invalid filters.", "issues": [...]}` | The request fails the schema. |
| `503` | `{"error": "..."}`, Python's message | The database can't be reached, or Ollama is down or too slow (only when a text is typed). |
| `502` | `{"error": "The journal service is not available."}` | Python failed or can't be reached, or its answer failed the schema. |

### `GET /api/journal/body-parts`

**Success:** `200`, a list of strings: the body parts in this user's notes.

**Errors:** `503` with Python's message when the database can't be reached. `502`, `{"error": "The journal service is not available."}`, for any other failure.

### `GET /api/journal/timeline`

**Success:** `200`, a list of points: `note_id`, `note_date` (`YYYY-MM-DD`), `body_part`, `severity` (1 to 10). Ids and fields only, never note text. Oldest first. Notes with no date, body part or severity are left out, and over the point limit only the newest are kept.

**Errors:** `503` with Python's message when the database can't be reached. `502`, `{"error": "The journal service is not available."}`, for any other failure.

### `GET /api/journal/summary`

**Query (both optional):** `date_from`, `date_to` (`YYYY-MM-DD`). A note or PDF with no date is left out when a date is given.

**Success:** `200`, `{injuries: [...]}`, most recently active first, the group with no body part last. Each injury: `body_part` (lower case, "left", "right", "both" and "bilateral" removed; `null` = none named), `first_date`, `last_date`, `note_count`, `highest_severity`, `latest_severity`, `pain_change` (`null` with fewer than two dated levels; `trend` is `lower`, `higher` or `about_the_same`, within 1 point, and `text` is written by code), `notes` (`note_id`, `note_date`, `severity`, `cause`, `side`) and `documents` (`document_id`, `doc_date`, `title`, `doc_type`, `doctor`, `clinic`, `diagnosis`, `medications`, `follow_ups`, `side`). A missing value is `null`. Fields only, never note text, and no model. Over the limit (2,000 notes, 200 PDFs) only the newest are kept.

| Status | Body | When |
| --- | --- | --- |
| `400` | `{"error": "Invalid dates.", "issues": [...]}` | A bad date, or `date_from` after `date_to`. |
| `503` | `{"error": "..."}`, Python's message | The database can't be reached. |
| `502` | `{"error": "The journal service is not available."}` | Python failed, or its answer failed the schema. |

### `POST /api/journal/summary/highlights`

**Body:** `{body_part, date_from?, date_to?, skip?}`. `skip` (0 to 2000, default 0) passes over the newest notes, so the next 10 are read. `body_part` is required: the injury as the summary names it, or `null` for the group with no body part. Unknown fields are refused. Max 200 characters, no NUL.

**Success:** `200`, `{status, highlights, notes_read, notes_in_range, dropped}`. `status` is `ok`, `none_found` (the model found nothing, or the injury has no notes) or `could_not_check` (no quote passed the check, even after one retry). Each highlight is `{note_id, note_date, category, quote}`, with `category` one of `where`, `treatment`, `helped`, `not_helped`, `effect` or `limit`. The model only picks sentences: Python keeps a quote only if it is word for word in one of the notes read and is not about another body part, so the page never shows words the model wrote. One call reads at most 3 notes of the injury in the range, newest first after `skip`; `notes_read` says how many, and `notes_in_range` how many the injury has. `dropped` counts items that failed the check.

This is the only journal route that calls a model. It makes one call, and a second if no quote passed. The TS API waits up to 90 s (`HIGHLIGHTS_TIMEOUT_MS`).

| Status | Body | When |
| --- | --- | --- |
| `400` | `{"error": "Invalid injury or dates.", "issues": [...]}` | A missing `body_part`, a bad date, an unknown field, or `date_from` after `date_to`. |
| `503` | `{"error": "..."}`, Python's message | The database can't be reached, or Ollama is down or too slow. |
| `504` | `{"error": "The highlights could not be made right now. Try again."}` | It took longer than the TS API's 90 s limit. |
| `502` | `{"error": "The highlights could not be made right now. Try again."}` | Python failed, or its answer failed the schema. |

## The AI service (what the TS API calls)

FastAPI answers on `:8000`. The page never calls it directly. FastAPI's own pages (`/docs`, `/redoc`, `/openapi.json`) are switched off, because they would answer without a session.

| Method and path | Request | Success | Called by |
| --- | --- | --- | --- |
| `POST /agent/stream` | as `/api/agent/stream` | `200`, the event stream, and the `X-Request-ID` header | TS API |
| `POST /agent/confirm` | as `/api/agent/confirm` | `200`, the confirm result | TS API |
| `GET /facts` | none | `200`, `{facts: [{id, text}]}` | TS API |
| `DELETE /facts/{fact_id}` | none | `204`, no body | TS API |
| `POST /notes` | as `/api/notes` | `200`, `{note_id, chunks, created}` | TS API |
| `GET /notes/{note_id}` | none | `200`, the note | TS API |
| `PUT /notes/{note_id}/fields` | as `/api/notes/:id/fields` | `200`, the note | TS API |
| `DELETE /notes/{note_id}` | none | `204`, no body | TS API |
| `POST /journal` | as `/api/journal` | `200`, the list of notes | TS API |
| `GET /journal/body-parts` | none | `200`, the list | TS API |
| `GET /journal/timeline` | none | `200`, the list | TS API |
| `GET /journal/summary` | optional `date_from`, `date_to`; `422` if backwards | `200`, `{injuries: [...]}` | TS API |
| `POST /journal/summary/highlights` | `{body_part, date_from?, date_to?, skip?}`; `422` if invalid | `200`, `{status, highlights, ...}` | TS API |
| `POST /documents` | multipart, one PDF in `file` | `200`, `{document, created, chunks, blank_pages}` | TS API |
| `GET /documents` | none | `200`, `{documents: [...]}` | TS API |
| `PUT /documents/{document_id}/fields` | as `/api/documents/:id/fields` | `200`, the document | TS API |
| `GET /documents/{document_id}/file` | none | `200`, the PDF bytes | TS API |
| `DELETE /documents/{document_id}` | none | `204`, no body | TS API |
| `POST /auth/login` | `{email, password}` | `200`, `{session_id}` | TS API |
| `POST /auth/logout`, `POST /auth/logout-all` | `X-Session-Id` header | `204`: this session, or every session of the user, has ended | TS API |
| `GET /auth/me` | `X-Session-Id` header | `200`, `{email}` | TS API |
| `POST /auth/invite` | `{code, email, password}` | `200`, `{session_id}` of the new account | TS API |
| `POST /auth/reset` | `{code, password}` | `204`: the password is changed, and every session and other reset link of the user has ended | TS API |

**The account routes** refuse with `detail` as `{"code", "message"}`:
`401` `bad_login` (a wrong password and an unknown email alike), `401` `no_session`, `400` `bad_link` (unknown, used or ended), `409` `email_in_use`, `422` `weak_password` (12 to 1,024 characters). A body that fails the Pydantic model (a missing field, an email that can't be one, a field over 2,000 characters) gets the usual `422` list, without the `input` FastAPI adds: it would repeat the password or the code.

**How Python answers errors.** The body is `{"detail": ...}`, with one exception: an unhandled exception (`500`) gets Starlette's default plain-text answer, `Internal Server Error`, not JSON. A client must not assume every error body parses as JSON.

| Status | When |
| --- | --- |
| `400` | The `Content-Length` header is not a number. `POST /documents`: no file, or more than one (`bad_upload`). |
| `401` | No session, or an ended one (`no_session`): every route but `POST /auth/login`, `/auth/invite` and `/auth/reset`. A wrong log in (`bad_login`). |
| `404` | `GET /notes/{id}`, `PUT /notes/{id}/fields` or `DELETE /notes/{id}`: no such note for this user. `DELETE /facts/{id}`: no such fact for this user. `POST /agent/confirm`: no pending proposal with this key in this user's chat. |
| `413` | The body is larger than 1,000,000 bytes. A declared `Content-Length` over the limit is refused before the body is read. Without one, the body is read and counted until it goes over the limit. `POST /documents` is the exception: it allows about 10 MB and answers the coded `too_large` body in both cases. |
| `422` | The request fails the Pydantic model: a missing or unknown field, a value out of range, a NUL character. `detail` is FastAPI's list of problems. Two exceptions. `weak_password` on the account routes is a coded object. `POST /documents`: its refusals (`too_many_pages`, `no_text`, `empty`, `unreadable`) are `422` with `detail` as an object, `{"code": ..., "message": ...}`, not a list. |
| `503` | Ollama is down, can't be reached or is too slow, after one retry (any endpoint). The database can't be reached (any endpoint, except the upload's `save_failed`). `POST /agent/confirm`: the write failed. `DELETE /documents/{document_id}`: the file could not be removed, so nothing was deleted. |
| `500` | Anything else. |

- Every request body rejects unknown fields (`StrictRequest`), so a misspelled field is an error, not ignored.
- On the agent stream, a failure after the start becomes an `error` event, as on the TS API.

## Document endpoints

The document routes are designed here from the [PDF ingestion spec](pdf-ingestion-spec.md) and the [data model](data-model.md). Each exists on both hops: the page calls `/api/documents...` on the TS API, which calls the same path without `/api` on Python.

**The document** (used by the upload, the list and the fix): `id`, `title` (the original file name, shown as the title), `page_count`, and the 8 extracted fields: `doc_date` (`YYYY-MM-DD` or null), `doctor`, `clinic`, `diagnosis`, `medications`, `follow_ups`, `body_part` (text or null) and `doc_type` (`report`, `letter`, `lab_result` or null). The 8 fields never hold the patient's name, but the title is the file name, so it holds the name if the file name does.

### `POST /api/documents` and `POST /documents`

- **Request:** a multipart upload with one PDF in a field named `file`, and nothing else. The TS API counts the bytes as they arrive (10 MB) and checks the first bytes (`%PDF-`) before passing the file on; Python checks again.
- **What it does:** everything inside the request, no queue: same-hash check, page count, text check, parse, chunk, extract the fields, embed, save (the steps in the spec's "The upload, step by step"). It can take up to the 2 minutes the system design allows for 50 pages, so the TS API's timeout for this route is longer than for the others (120 seconds, `DOCUMENT_UPLOAD_TIMEOUT_MS` in `api/src/config.ts`), and New entry shows "Reading this PDF… it can take up to 2 minutes" while it waits.
- **Success:** `200`, `{"document": {...}, "created": true, "chunks": 9, "blank_pages": []}`. `blank_pages` lists the pages (from 1) of a partly scanned file that have no text, so are not searchable, and the page warns about them. A repeat upload (`created: false`) lists them again, found from the file just sent, so the warning is not lost when the first answer never arrived. `document` is the same object the list and the fix return (`id`, `title`, `page_count` and the 8 fields), so the page has one shape to read. `created` is false when the same file was already saved (found by its hash): the saved document comes back, only the text check runs again (for `blank_pages`), and nothing new is added. The exception is a document with no chunks for the current `EMBED_MODEL`: it is read and embedded again, and `created` is still false.
- **Errors:** each refusal has a status, a `code` and a message, written once in the spec's "Refusals" (`not_pdf` 415, `too_large` 413, `too_many_pages` 422, `no_text` 422, `empty` 422, `unreadable` 422, `bad_upload` 400, `fields_failed` 503, `model_down` 503, `save_failed` 500). Python's body is `{"detail": {"code": "...", "message": "..."}}`, and the TS API passes it on only when it matches that shape. Python never answers `502` here: on the TS API `502` stays "the AI service is not available". No file, or more than one, is `bad_upload` `400` with the message "Upload exactly one PDF file." Python answers it in the same coded body (built). The TS API checks first and answers the same coded body as Python, so the page reads one shape. It also answers `not_pdf`, `too_large` and `empty` itself, with the coded body, before Python sees the file.
- **Built:** Python's `POST /documents` runs the whole upload and saves the document (`app/ask_notes/ingest_document.py`). The TS API route (`api/src/documents/routes.ts`) reads the multipart body with Node's own `Response.formData()` over a stream that counts the bytes (no new dependency), checks one file in `file`, `%PDF-` and 10 MB, and sends a new form to Python. **Measured** (3 fake PDFs, real models, `injury_eval`): 39 pages 8.2 s, 2 pages 6.3 s, 1 page 3.5 s; the 120 s timeout is about 15 times the longest, because one model call alone may wait 60 s and retry once.
- **Nothing is half saved:** every refusal leaves the database and `data/docs/` as they were.

### `GET /api/documents` and `GET /documents`

- **Request:** none. One user and at most about 50 documents, so there are no filters and no paging.
- **Success:** `200`, `{"documents": [...]}`, each a document as above. Newest `doc_date` first, documents with no date last, then newest upload first. The page opens the fix form from this list, so it needs no extra call.
- **Errors:** `503` with Python's message when the database can't be reached. `502` on the TS API, `{"error": "The documents service is not available."}`, when Python fails in another way or can't be reached.

### `PUT /api/documents/:id/fields` and `PUT /documents/{document_id}/fields`

- **Request:** `id` in the path, a whole number of at least 1. The body has all 8 fields, all required, and null means unknown (a missing field would clear it, so leaving one out is an error), the same rule as a note's fields. `doc_date` is a real date as `YYYY-MM-DD`; `doc_type` is `report`, `letter`, `lab_result` or null; a changed text field has a length limit (200 characters for `doctor`, `clinic` and `body_part`, 2,000 for the others), checked in Python only; a longer value that is already saved may stay. Unknown fields are rejected.
- **What it changes:** only these 8 fields. The hash, the file, the chunks and the vectors stay as they are.
- **Success:** `200`, the corrected document.
- **Built in Python:** the text limits are 200 characters for `doctor`, `clinic` and `body_part`, and 2,000 for `diagnosis`, `medications` and `follow_ups`. The limit applies to a value that changes: a value already saved that is longer (from before the limit) is kept when another field is edited, and a longer new value is `422` with `{"detail": {"code": "too_long", "message": ...}}`, which the TS API answers as `400` with `{"error": message}`. The TS API checks no length, because only Python knows the saved value. Text of only spaces is saved as null, a NUL character is refused, an unknown key is `422`. Python's `404` body is `{"detail": "Document not found."}`.
- **Errors:**

| Status | Body | When |
| --- | --- | --- |
| `400` | `{"error": "Invalid document id or fields."}` | The id or the body fails the schema. |
| `404` | `{"error": "Document not found."}` | No such document for this user. Another user's document also gives 404, not 403. |
| `503` | `{"error": "..."}`, Python's message | The database can't be reached. |
| `502` | `{"error": "The documents service is not available."}` | Python failed or can't be reached. |

### `GET /api/documents/:id/file` and `GET /documents/{document_id}/file`

- **What "open a page" means:** the page has no saved text of its own (the data model keeps the chunks, the page number and the section title, not the page text). So the route returns the saved PDF, and the web page opens it at the cited page with `#page=N` after the URL, which the browser's PDF viewer understands. No page is rendered on the server, so no library is needed.
- **Request:** `id` in the path, a whole number of at least 1.
- **Success:** `200`, the file bytes, `Content-Type: application/pdf`, `Content-Disposition: inline; filename="document-<id>.pdf"` (never the original file name), and `X-Content-Type-Options: nosniff`. The file is only ever served as `application/pdf`, to be opened by the browser's own PDF viewer, which runs a PDF's scripts in its own sandbox. A `Content-Security-Policy: sandbox` header is not set, because it is known to stop Chrome's own PDF viewer. Tested in Chrome: a citation opens the PDF at its page without the header (D32 in the [threat model](threat-model.md)).
- **Errors:** `400` `{"error": "Invalid document id."}`. `404` `{"error": "Document not found."}` when there is no such document for this user, and `{"error": "The file is missing. Upload it again."}` when the row exists but the file does not (the next upload of the same file writes it again). `503` and `502` as above.
- **Each opening is recorded** in the audit log, by the document's id. If that row can't be saved, the PDF is not sent (`503` when the database can't be reached).
- **The path never comes from the request:** the file is found from the `documents` row, never from a name or path the client sends.

### `DELETE /api/documents/:id` and `DELETE /documents/{document_id}`

- **Request:** `id` in the path, a whole number of at least 1. No body.
- **What it does:** deletes the document, its chunks and its file, for good. There is no undo. Then every open web chat of this user forgets its earlier messages, its summary and a waiting question, so the agent can't repeat what was deleted. Waiting Confirm cards stay.
- **Success:** `204`, no body.
- **Errors:** `400` `{"error": "Invalid document id."}`. `404` `{"error": "Document not found."}` when there is no such document for this user. `503` `{"error": "This PDF was not deleted, because its file could not be removed. Try again."}`: everything is still there. `503` with Python's message when the database can't be reached. `502` `{"error": "Deleting this document failed. Try again."}`. Deleting again is always safe. The page treats a `404` as deleted, because the answer to an earlier try may have been lost.
- A delete that fails clears no chat.

### Citations from a PDF (changes the `done` event's `citations`)

`askNotes` keeps its contract: the same request and the same events. Its sources are now notes **and** document pages.

- **A note citation is unchanged:** `note_id`, `chunk_id`, `start`, `end`, `quote`. Nothing is added to it, so today's clients keep working.
- **A PDF citation** has `document_id` in place of `note_id`, and no `start` or `end`: `document_id`, `chunk_id`, `page`, `section_title`, `quote`, and for display `title` and `doc_date`. The `quote` is word for word from the saved chunk text.
- **How a client tells them apart:** a citation has `note_id` or `document_id`, never both. The Zod schema is a union on that. The page opens a note citation with `GET /api/notes/:id`, and a PDF citation with `GET /api/documents/:id/file#page=N`.
- **A mixed answer** (note and PDF) carries both shapes in one list.
- **Built:** `Citation` in `app/ask_notes/answer.py` has both shapes and is written out with the keys of its own kind only. The Zod union is in `api/src/agent/schemas.ts`. The page's open link is built.

There is no `/report` route. The doctor summary replaced it: see `GET /api/journal/summary` above.

## Error catalog

One list for the whole app. The page shows the `error` text as it is.

| Status | Where | Meaning | What the user can do |
| --- | --- | --- | --- |
| `400` | TS API | The request is wrong: the body fails the schema, or an id is not a number. `issues` lists the problems. A body that is not valid JSON has no `issues`: `{"error": "The request is not valid JSON."}`. | Fix the input. A bug in the page if it comes from a normal click. |
| `401` | TS API, Python | Not logged in, or the session ended: `code` is `no_session`. A wrong email or password: `bad_login`. | Log in, or ask for a reset link. |
| `400`, `409`, `422` with a `code` | TS API, Python | An invite or reset link that does not work (`bad_link`), an email that has an account (`email_in_use`), or a password that is too short (`weak_password`). | What the message says. |
| `403` | TS API, Python | The request comes from a foreign website: its Host or Origin is not in the allowed list. Or, on the TS API, a write has no Origin. Refused before the body is read. The TS API sends `{"error": ...}`, Python `{"detail": ...}`. | Open the app at `http://localhost:5173`, or add the address to `ALLOWED_HOSTS` or `ALLOWED_ORIGINS`. |
| `404` | TS API, Python | The note, the document, the fact or the pending save does not exist for this user. | Reload, or ask again. |
| `413` | TS API, Python | A JSON body over the TS API's limit of 100 KB: `{"error": "The request is too large."}`. Python has its own limit of 1 MB, which a request through the TS API never reaches. | Send less. A PDF upload has its own 10 MB limit, with code `too_large`. |
| `415`, `413`, `422`, `503`, `500` with a `code` | TS API, Python | A PDF upload was refused: `not_pdf`, `too_large`, `too_many_pages`, `no_text`, `empty`, `unreadable`, `fields_failed`, `model_down` or `save_failed`. The page chooses its text from the `code`. Table in the [PDF ingestion spec](pdf-ingestion-spec.md). | What the message says, for example upload a PDF with selectable text. |
| `422` | Python | The body fails the Pydantic model. The TS API checks the same rules first. The page never sees a `422`: the TS API turns it into `502` (on the agent stream, into an `error` event). The one exception is a PDF upload: its refusals (`too_many_pages`, `no_text`, `empty`, `unreadable`) are `422` with a `code`, passed through. | A bug in the schemas. The contract test (`api/tests/python-contract.test.ts`) compares the main schema properties, not every validator, so drift can go unseen. |
| `502` | TS API | Python can't be reached, failed, or answered something the schema does not allow. | Start the AI service, then try again. |
| `504` | TS API | Python did not answer within the call's time limit: `{"error": "The AI service took too long to answer. Try again. If it happens again, restart the AI service."}`. Saving a note, Confirm and the highlights have their own text, above. | Try again. If it happens again, restart the AI service. |
| `504` | TS API | A PDF upload took longer than 120 seconds. Python may still finish and save it. `{"error": "Reading this PDF took too long. It may still finish: check your documents, then try again."}` | Check the document list. Uploading the same file again says "already saved". |
| `503` | TS API, Python | The database can't be reached (`The journal is unavailable. Is the database running? Try again.`), Ollama is down or too slow, a model is not installed (`The embedding model is not installed. Run: ollama pull nomic-embed-text`, with the real name), a confirmed write failed (nothing saved), or a PDF's file could not be removed (nothing deleted). The TS API passes Python's message on as `{"error": ...}`, on every route above that lists a `502`, and the page shows it. A PDF upload also gives `fields_failed` and `model_down` with a `code`. | Start the database or Ollama, or run the `ollama pull` command, whichever the message names, or press Confirm again. It can't save twice. |
| `500` | Python | An unexpected bug. The TS API turns it into `502`, except `save_failed` on a PDF upload, which keeps its `500` and its `code`. | Report it, with the `X-Request-ID` if there is one. |
| `error` event | Agent stream | The run failed after the stream started. | Ask again. |

**Known gaps**

- **The agent stream has no time limit on the TS API.** A question has a 90 s budget, but it runs inside Python, so it does not help when Python itself is stuck: the page then waits until Node's own limit.
- **Some rare bad requests still get Express's HTML error page**, not `{"error": ...}`: for example a broken `%` code in the URL, or a body with an unknown `Content-Encoding`. The page never sends one.
- **Some of Python's status codes are lost on the TS routes.** A `401` `no_session` is passed on by every route. A `503` is passed on with its message. Confirm, the note routes, the document routes and a fact's delete also pass on a `404`. Any other Python error becomes `502`.
- **The `X-Request-ID` header stops at the TS API.** Python sends it on the agent stream, but the TS API does not pass it to the page, so a user can't quote it.

## Planned for Project 4.2

**Planned, not built.** The page calls the `/api/...` path; Python has the same path without `/api`.

### Who must be logged in

- Every route needs a session, except: log in, the invite and reset links, the privacy text, the demo button and the health checks.
- The session travels as a cookie to the TS API, and as `X-Session-Id` to Python.
- No session or an ended one: `401` `no_session`. Only this code leads the page to log in. Not agreed to the current privacy text: `403` `consent_required`, except on the privacy text, `GET /api/auth/me`, agreeing, log out, download and delete account. Demo accounts need no consent (`needs_consent` is false): the one exception (#238, #239).

### One error format (#241)

```json
{"error": {"code": "busy", "message": "Busy, try again.", "request_id": "..."}}
```

Codes are fixed words. A `429` has `Retry-After`. A `5xx` never carries Python's own text for an unexpected failure.
Error events in the answer stream have the same three fields.

### Accounts

The routes of #220 are built: see [`/api/auth/...`](#accounts-apiauth). #235 adds `429` to log in, the invite and the reset. The rows for `me` and the invite show what #239 adds.

| Route | Request | Success | Refused | Issue |
| --- | --- | --- | --- | --- |
| `GET /api/auth/me` | none | `200` `{email, demo, needs_consent}` | `401` | #239, #238 |
| `POST /api/auth/invite` | `{code, email, password, agreed, version}` | `204` and the cookie | `400` `bad_link`, `409` `email_in_use`, `422` `weak_password`, `429` | #239, #235 |
| `POST /api/auth/consent` | `{version}` | `204` | `401`, `422` | #239 |
| `POST /api/account/delete` | `{password}` | as today | adds `429` | #235 |
| `POST /api/account/export` | `{password}` | `200`, a zip as it is made | `403` `wrong_password`, `403` `demo`, `429` | #239 |
| `GET /api/privacy` | none | `200` `{name, contact, version}` | | #239 |
| `POST /api/demo` | none | `204` and the cookie | `429`, `503` `demo_off` | #238 |

**An invite for an email that has an account** answers `409`: "This email already has an account. Log in, or ask for a reset link." The invite stays unused. Only someone holding a valid invite can learn this, and each try counts against the limit for links (#235).

### PDF jobs (#222, #224)

- `POST /api/documents`: `202` `{job_id}`. A file saved before still answers `200` as today; one with an unfinished job answers `202` with that job's id. Cheap refusals (`415`, `413`, `422` `empty`) as today; `409` `library_full`; `403` `demo` (uploads are off for demo accounts, #238); `429`.
- `GET /api/documents/jobs`: `200` `{jobs: [{id, title, state, code, document_id, chunks, blank_pages, hidden_pages, tries, created_at}]}`. `hidden_pages` not empty: the page says "This PDF has hidden text on page N." (#280). This user's unfinished jobs, those of the last 24 hours, and dead ones (30 days).
- A job the page was watching that is no longer listed (its first upload failed) shows "Not saved. Upload it again."
- **The page asks every 2 seconds** while a job is unfinished, and again after a reload. It shows Waiting, Waiting to try again, Reading, Saved, or Not saved with the reason.

### A changed PDF file (#280)

`GET /api/documents/:id/file` answers `409` `file_changed`: "This file changed on the server, so it was not opened.
Upload it again." A job that reads a changed file ends `failed` with the same code.

Uploading the same PDF then replaces the changed file, under its lock, and answers `200` with the same document.

### Report an answer (#245)

| Route | Request | Success | Refused |
| --- | --- | --- | --- |
| `POST /api/reports` | `{question?, answer?}`, at least one, each with a size limit | `204` | `400`, `401`, `429` |

It saves only the text sent, for the user of the session. No route reads a report.

### Off switches (#278)

A switched-off route answers `503` with a fixed code and a message the page shows.

| Off | Code | Refused |
| --- | --- | --- |
| Answers | `answers_off` | Questions and "Show treatments and effects". A crisis or medical warning is still sent, and no model writes an answer |
| Saves | `saves_off` | Adding or editing a note or its fields, a PDF's fields, and confirming a save. A waiting save is kept. Cancel, confirming a database question and deletes still work |
| Uploads | `uploads_off` | PDF upload |
| Demo (#238) | `demo_off` | Starting a demo: "The demo is closed for now." |

### Health (#234)

| Route | Who | Answer |
| --- | --- | --- |
| `GET /api/health` | anyone | `200`, the TS API is alive |
| `GET /api/ready` | anyone | `200` ready, or `503` not ready. Never says which part |
| `GET /health` (Python) | inside only | `200`, alive. Checks nothing else, under 100 ms |
| `GET /ready` (Python) | inside only | `200`, or `503` naming the failing part: database, migrations, Ollama and its models, worker. Kept 10 s |

### The answer stream

As today, with these additions:

- `waiting`: sent while the question waits in line. After 30 seconds, an `error` event with code `busy` (#235).
- The `200` is sent only after Python accepted the question, so `401` and `429` arrive as statuses.
- **Stop button or a lost connection:** the agent stops before its next step (#229). A confirmed save is never stopped half way.
- **Quote check, unchanged:** text events are the answer as written, not yet checked. A failed check sends `reset`. Only the `done` event is the checked answer, with its citations.

### Other changes

- `POST /api/journal`: `limit` (50, at most 100) and `cursor`; answers `notes` and `next_cursor` (#241).
- `PUT /api/notes/:id/fields`: also `injury` and `cause` (#237).
- `X-Request-ID` reaches the page (#229).
- "Show treatments and effects" waits in the same line: `503` `busy`.
