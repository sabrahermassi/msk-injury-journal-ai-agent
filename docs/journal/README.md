# Journal (Project 4.1)

The web app has five pages: Today, Ask your journal, New entry, Search and Doctor summary. This doc covers four of them,
**Today**, **New entry**, **Search** and **Doctor summary**, all reading your saved data from Postgres. The app opens on Today: the
pain chart and the five latest notes. New entry is where you write a note and
check its fields, or upload a PDF; Search (called Journal in the code) searches your notes with filters in plain SQL; the
Doctor summary lays out each injury's notes and PDFs by date, to show at a visit. New entry and Search replace
Project 1's Search page, which read the old JSON file (`data/semantic_search/notes.json`) instead of the notes the
agent uses.

## Files

| File                            | Job                                                                         |
| ------------------------------- | --------------------------------------------------------------------------- |
| `app/journal/notes.py`          | The queries: notes (newest first, or matching the text), body parts, timeline |
| `app/journal/router.py`         | `POST /journal`, `GET /journal/body-parts`, `GET /journal/timeline`, `GET /journal/summary`, `POST /journal/summary/highlights` |
| `api/src/journal/`              | TS API: the same five under `/api/journal`, Zod schemas                     |
| `web/src/journal/`              | `TodayPage.tsx` (the first page); `NewEntryPage.tsx` with `AddNote.tsx` (write a note) and `CheckFields.tsx` (fix its fields); `JournalPage.tsx` (the search); `Timeline.tsx` (the chart on Today); `SummaryPage.tsx` (the doctor summary); `NoteList.tsx` lists notes a few rows at a time |
| `tests/journal/`                | Its tests (`test_notes.py` needs Postgres running)                          |

## How it works

- **Filters are plain SQL**: body part matches when it contains the text, any case ("knee" also finds
  "Right knee"); severity is a minimum (6 includes 7); From and To include both dates. No
  language model guesses them, unlike the agent's searchNotes, which has no date filter and reads the
  filters from your words. A note without a date never matches a date filter. The page filters your PDFs
  itself, with the same body part and date rules.
- **No notes show until your first search.** The page first opens with the filters; press
  Search. The results then stay, also when you leave Search and come back, until your next search.
- **No text and no filter**: nothing is sent; the page says "Type something to search for, or pick a
  filter." Your newest notes are on the New entry page.
- **No text, with filters**: the newest notes that pass them first, notes without a date last.
- **Text**: the same search the agent uses (`best_search`): BM25 and vector search fetch 50 chunks,
  fused 0.3 / 0.7, then the MiniLM cross-encoder scores each chunk against your text. Filters apply first.
  Each note scores by its best chunk, best note first; the score shown is MiniLM's (higher = closer, not 0 to 1).
- **Unrelated notes are hidden** (a relevance threshold): a note whose best chunk scores under `MIN_MATCH`
  (−11.5) doesn't show, so "zzqx" says "No notes or documents match this search." The value comes from the golden set:
  the highest cutoff that keeps recall@5 at 98%, the same as no cutoff (−11 gives 96%, −5 gives 83%). It
  is low on purpose: missing a real note is worse than showing an extra one, so only clearly unrelated
  notes go.
- **Nonsense shows nothing**: −11.5 alone can't hide it ("zzqx" scores about −11.3 against every note),
  so each search is also checked as a whole. When no note shares a word with the text (BM25 finds
  nothing) and even the best note scores under `CLEAR_MATCH` (−9), the page says "No notes or documents match this
  search." Real text nearly always shares a word with a note; when it uses other words, MiniLM scores
  the right note well above −9. Check the cutoff again after changing the search:
  `uv run --env-file .env.eval python -m app.rag_evals.threshold --mode weighted-0.7+minilm --thresholds -100 -12 -11.5 -11 -10 -9 -5`
- FastAPI loads MiniLM when it starts (`warm_up`), so the first text search doesn't wait for it. If it can't
  load then (not downloaded yet and no network), FastAPI still starts and the first search tries again.
- **One user**: every query filters on `user_id`, like the rest of the app.
- **Limits**: 50 notes per search; when a search returns 50, the page says "(the first 50)", even if
  exactly 50 match; 10 rows show at first, **Show
  more** adds 10; text up to 1,000 characters; Zod checks every request before Python.
- Note text goes to the user's own page only, never to the logs.

## Adding a note (New entry page)

- **Save**: the box on the New entry page sends the text to `POST /api/notes` → Python `POST /notes`, the same ingest as
  before. The language model reads the body part, severity and date. Saving the same text twice keeps one
  note, and the page says "already saved".
- **Confirm or fix**: the page then shows the fields it read. "Looks right" closes them; "Save fixes" sends
  all three to `PUT /api/notes/:id/fields` → Python `PUT /notes/{id}/fields`. An empty field means unknown
  (null). A wrong field would otherwise end up silently in the filters, counts and timeline.
- **Checks** (Zod, then Python again): body part up to 100 characters, no NUL; severity a whole number 1–10;
  a real date; all three keys sent, no others. A note that isn't yours is a 404. The fix is an `UPDATE` with
  parameters, on `id` and `user_id`, and the log keeps the note id only.
- Below the box, **Latest notes** lists your newest notes, 5 rows at first. After saving or fixing, it
  reloads. The Search page's body part dropdown reloads each time you open it.
- A draft note and half-typed PDF corrections stay when you switch pages, and the lists and counts reload on
  each visit.

## Deleting a note

- Each note in the results and in **Latest notes** has a **Delete** button. A second click on the page confirms it. It is final:
  no trash and no undo.
- The note's chunks go with it, so search, the chart, the body part dropdown and the doctor summary no longer show it. The same
  text can be saved again.
- Every open chat on the Ask page forgets its memory. An answer already on the page can still show a quote from the note;
  opening it says "This note was not found. It may have been deleted."
- Facts the agent remembered are not linked to a note, so they stay.

## Injury timeline

- A line chart of severity (0–10) by date for one body part; the dropdown picks it, the one with the most
  notes first. Hover or tab to a point for its date and severity; "Show as a table" lists them.
- One SQL query on the saved fields (`GET /journal/timeline`): no language model. It sends note ids and
  fields only, never note text. Body parts are in lower case, like the dropdown.
- A note without a date, a severity or a body part can't be placed, so it isn't on the chart. Fixing its
  fields puts it there. Up to 1,000 points.
- Drawn in plain SVG: no chart library, so no new dependency. It is on Today, and reloads each time you open it.

## Doctor summary

- A sidebar page to show at a visit. One card per injury, most recently active first: first and last date, notes and PDFs, highest and latest pain, and a line like "Pain 7 on Mar 2, 2026, 3 on Apr 10, 2026 (lower than at first)".
- Layer 1 is plain SQL and plain code (`app/journal/summary.py`, `GET /journal/summary`) with no language model, so every line is true. Layer 2 is the button below. Note text is not sent; "Show note" fetches it. A PDF shows doctor, diagnosis, medications and follow-ups, with "Open PDF". A missing value says "not recorded".
- Body parts are grouped with "left", "right", "both" and "bilateral" removed. "Back" and "lower back" stay separate injuries.
- The pain-change line compares the first and latest note that have a date and a level: lower, higher, or about the same (within 1 point, `ABOUT_THE_SAME`).
- From and To dates filter notes and PDFs; an item with no date is left out when dates are picked. Print uses the browser's print.
- At most 2,000 notes and 200 PDFs, the newest. Measured: 0.04 s in Python and 0.044 s through the TS API, with 80 notes and 26 injuries.
- **Treatments and effects (layer 2, on demand).** A "Show treatments and effects" button on each card. One model call reads the newest 10 notes of that injury (labelled as data) and picks sentences, each with a tag: treatment, effect or limit. The page shows only the sentence, word for word, with its tag, date and a link to the note. Code (`app/journal/highlights.py`) drops any sentence that is not word for word in the note it names, using the same check as askNotes. If nothing passes, it tries once more, then says "No highlights could be shown" and why. The page says "Picked by AI, quoted from your notes". Nothing is saved; each click asks the model again.
- The query log gets one `summary` row per click: note ids, tokens and times, never text.
- **Measured** (`uv run --env-file .env.eval python -m app.journal.highlights_eval`: it refuses any database not ending in `_eval`; `qwen2.5:3b`, 10 made-up injuries with 48 sentences marked by hand in `eval/journal/highlights.json`, notes in `injury_eval`):

| | First prompt | Final prompt |
| --- | --- | --- |
| Marked sentences found | 17 of 48 (35%) | 25 of 48 (52%) |
| Found with the right tag | 10 of 17 | 23 of 25 |
| Items shown | 20 | 28 |
| Items dropped by the check | 5 | 2 |
| Injuries that could not be checked | 0 | 0 |
| Seconds per injury (mean, longest) | 2.8, 5.0 | 2.4, 4.7 |

- The final prompt adds "go through every note" and one example with made-up text. It was tuned on these same 10 injuries, so 52% is probably high for new notes. "Items shown" can include sentences nobody marked; they are real sentences, but the eval does not say whether they belong.
- Time grows with the notes: 20 notes of double length took 62 to 65 s, at the 60 s model limit, so only the newest 10 are read (about 11 to 14 s). The TS API waits 90 s. A page of 25 notes reads the newest 10 and says so.
- Known limits: the 3B model misses about half of the sentences, and sometimes picks a pain score such as "a 3 out of 10" as an effect. The summary does not claim to be complete.

## Loading and errors

- On the first load, the page says so ("Searching your notes…", "Loading the timeline…", "Loading your
  latest notes…"). A later refresh is silent: the old list or chart stays until the new one arrives. The
  button that started it is disabled, so a double click sends nothing twice.
- A failed load says what probably went wrong and has a **Try again** button that sends the same request.
  Notes, body parts, the timeline and the counts on the right fail separately: one failing never hides the others.
- Empty is not an error: "No notes or documents match this search." on the Search page, and "No notes yet. Write your
  first one above." on New entry.
- If the body part list fails to refresh after it loaded once, the old list stays and the page says it may
  be out of date; only a failed first load leaves the dropdown with just "Any".

## Decisions

| Choice                               | Instead of                     | Trade-off                                                                 |
| ------------------------------------ | ------------------------------ | ------------------------------------------------------------------------- |
| Plain SQL filters                    | The agent's searchNotes        | Exact and instant; you set the filters yourself instead of typing a sentence |
| Project 3's search with MiniLM       | Plain vector ranking           | Finds keyword matches and orders better; slower (MiniLM), first search loads it |
| Cutoff on MiniLM's score             | No cutoff                      | Nonsense lists nothing; a weak real match can be hidden, so the cutoff is set low |
| Best chunk per note                  | Whole-note vectors             | A long note ranks by its most relevant part                               |
