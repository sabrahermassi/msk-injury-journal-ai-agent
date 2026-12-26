# Journal (Project 4.1)

The web app has five pages: Your progress, Ask your journal, New entry, Search your journal and Doctor summary. This doc covers four of them,
**Your progress**, **New entry**, **Search your journal** and **Doctor summary**, all reading your saved data from Postgres. The app opens on Your progress: the
pain chart and the five latest notes. New entry is where you write a note and
check its fields, or upload a PDF; Search (called Journal in the code) searches your notes with filters in plain SQL; the
Doctor summary turns the pain areas you choose into one sheet with its sources, to show at a visit. New entry and Search replace
Project 1's Search page, which read the old JSON file (`data/semantic_search/notes.json`) instead of the notes the
agent uses.

## Files

| File                            | Job                                                                         |
| ------------------------------- | --------------------------------------------------------------------------- |
| `app/journal/notes.py`          | The queries: notes (newest first, or matching the text), body parts, timeline |
| `app/journal/router.py`         | `POST /journal`, `GET /journal/body-parts`, `GET /journal/timeline`, `GET /journal/summary`, `POST /journal/summary/highlights` |
| `api/src/journal/`              | TS API: the same five under `/api/journal`, Zod schemas                     |
| `web/src/journal/`              | `TodayPage.tsx` (the first page); `NewEntryPage.tsx` with `AddNote.tsx` (write a note) and `CheckFields.tsx` (fix its fields); `JournalPage.tsx` (the search); `LatestNotes.tsx` (what Search shows before a search); `Timeline.tsx` (the chart on Your progress); `SummaryPage.tsx` (the doctor summary); `NoteList.tsx` lists notes a few rows at a time |
| `tests/journal/`                | Its tests (`test_notes.py` needs Postgres running)                          |

## How it works

- **Filters are plain SQL**: body part matches when it contains the text, any case ("knee" also finds
  "Right knee"); Lowest pain is a minimum (6 includes 7); Date is the last 30 days, 3 months or year up to today, or your own From and To, which include both days. No
  language model guesses them, unlike the agent's searchNotes, which has no date filter and reads the
  filters from your words. A note without a date never matches a date filter. The page filters your PDFs
  itself, with the same body part and date rules.
- **Before a search, or with no text and no filter**, the page lists your newest 50 notes and every PDF, under **Latest entries**;
  **View all** on Your progress opens this list. After a search the results stay, also when you leave Search and come back.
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
- **Confirm or fix**: the page says the note is saved and shows the fields it read. **Done**, the main button, closes them and says so again; after a change it reads **Discard changes**.
  **Save fixes** turns on only after a change, and sends all three to `PUT /api/notes/:id/fields` → Python `PUT /notes/{id}/fields`. An empty field means unknown
  (null). A wrong field would otherwise end up silently in the filters, counts and timeline.
- **Checks** (Zod, then Python again): body part up to 100 characters, no NUL; severity a whole number 1–10;
  a real date; all three keys sent, no others. A note that isn't yours is a 404. The fix is an `UPDATE` with
  parameters, on `id` and `user_id`, and the log keeps the note id only.
- Below the box, **Latest entries** lists your newest notes, 5 rows at first. After saving, fixing or editing
  a note on any page, the open lists and counts reload. The Search page's body part dropdown reloads each time you open it.
- A draft note and half-typed PDF corrections stay when you switch pages, and the lists and counts reload on
  each visit.

A pain level is coloured wherever it stands as a number of its own: green for 1-3, amber for 4-6, red for 7-10. The colour only
groups the number you gave, and the number is always written too.

## Deleting a note

- Each note in the results and in **Latest entries** has an **Edit details** button, to correct its body part, pain level and date at any time.
- Each note in the results and in **Latest entries** has a **Delete** button. A second click on the page confirms it. It is final:
  no trash and no undo.
- A note shows its edit fields or the delete question, never both: opening one closes the other, and unsaved changes in the fields
  are dropped. **Cancel** closes the question and opens nothing.
- The note's chunks go with it, so search, the chart, the body part dropdown and the doctor summary no longer show it. The same
  text can be saved again.
- Every open chat of yours on the Ask page forgets its memory. An answer already on the page can still show a quote from the note;
  opening it says "This note was not found. It may have been deleted."
- Facts the agent remembered are not linked to a note, so they stay.

## Injury timeline

- A line chart of pain level (0–10) by date for one body part; the dropdown picks it, the one with the most
  notes first. Hover or tab to a point for its date and pain level; "Show as a table" lists them.
- One SQL query on the saved fields (`GET /journal/timeline`): no language model. It sends note ids and
  fields only, never note text. Body parts are in lower case, like the dropdown.
- A note without a date, a pain level or a body part can't be placed, so it isn't on the chart. Fixing its
  fields puts it there. Up to 1,000 points.
- Drawn in plain SVG: no chart library, so no new dependency. It is on Your progress, and reloads each time you open it.

## Doctor summary

- A sidebar page to show at a visit. You choose one or more pain areas and press "Write my summary"; the button is grey until you choose, and until then the page shows an outline of what will come.
- The result is one sheet by topic: when it started, where it hurts, how it has gone, what you tried, what helped, what did not, tests and diagnosis, medicines, and where you are now. Topics with nothing in them are listed together at the end, under "Nothing found for".
- Every line has a numbered source on the side. A note source opens the note under it, with the quoted words marked; a PDF source opens the PDF.
- "Quick facts" beside the sheet shows the first date, the highest and latest pain and the number of entries, by plain code. The sheet does not repeat them, and they have no source numbers.
- You can remove a wrong line from the sheet. Print shows the quick facts, the sheet and its sources. Nothing is saved: the sheet is gone after a reload, and when the facts it used change.
- Entries with no body part are not offered, because they can be about different injuries. The page says how many there are.
- **Facts, by plain code** (`app/journal/summary.py`, `GET /journal/summary`, no model): first date, first cause noted, side, first, latest and highest pain, and the diagnoses, follow-ups and medications from the PDFs. They are only as right as the saved fields, which the model read and you can correct.
- Body parts are grouped with "left", "right", "both" and "bilateral" removed. "Back" and "lower back" stay separate injuries.
- The pain line compares the first and latest note that have a date and a level: lower, higher, or about the same (within 1 point, `ABOUT_THE_SAME`).
- At most 2,000 notes and 200 PDFs, the newest. Measured: 0.04 s in Python and 0.044 s through the TS API, with 80 notes and 26 injuries. The API still accepts a date range; the page does not ask for one.
- **Your sentences, sorted by AI.** The model reads all notes of each chosen area, 3 per call, newest first, labelled as data, and picks sentences for six topics: where, treatment, helped, not helped, effect and limit. It writes nothing: code (`app/journal/highlights.py`) drops any sentence that is not word for word in the note it names, using the same check as askNotes. A wrong note number is mended when exactly one note holds the words. A sentence that names another body part and not this area is dropped (heel and Achilles count as one), so a line such as pain spreading to the leg can be lost. If nothing in a call passes, it tries once more, and the page says some picks could not be checked.
- A "cannot do" sentence is under "Where I am now" only when it is from the newest 10 notes of its area; an older one is under "How it has gone". Both show its date.
- The query log gets one `summary` row per call: note ids, tokens and times, never text.
- **Measured** (`uv run --env-file .env.eval python -m app.journal.highlights_eval`: it refuses any database not ending in `_eval`; `qwen2.5:3b`, made-up notes in `injury_eval`). `highlights.json` has 10 injuries with 48 sentences marked by hand, with the older tags treatment, effect and limit. `summary.json` has 6 injuries with 27 sentences for the six topics, marked by Claude.

| | Three tags, `highlights.json` | Six topics, `highlights.json` | Six topics, `summary.json` |
| --- | --- | --- | --- |
| Marked sentences found | 25 of 48 (52%) | 33 of 48 (69%) | 21 of 27 (78%) |
| Found with the marked tag | 23 of 25 | 21 of 33 | 19 of 21 |
| Items shown | 28 | 43 | 21 |
| Items dropped by the check | 2 | 3 | 0 |
| Injuries that could not be checked | 0 | 0 | 0 |
| Seconds per injury (mean, longest) | 2.4, 4.7 | 3.3, 4.7 | 2.5, 3.3 |

- Fewer marks match on `highlights.json` mostly because its old tags have no "helped".
- The instruction was tuned on these same injuries, so the numbers are probably high for new notes. "Items shown" can include sentences nobody marked; they are real sentences, but the eval does not say whether they belong.
- **Notes per call.** These cases have 2 or 3 short notes each, so they could not show that long histories failed. On the longer made-up notes of the golden set, with 10 notes per call the model often named the wrong note and the check threw the sentence away. With 3 per call:

| Area | Sentences kept, 10 per call | Sentences kept, 3 per call | Time, 3 per call |
| --- | --- | --- | --- |
| Knee, 10 notes | 5 | 14 | 17 s |
| Heel, 7 notes | 0 | 6 | 9 s |
| Lower back, 4 notes | 3 | 10 | 11 s |

- The "10 per call" counts were taken before the wrong-number and other-body-part rules.
- The TS API waits 90 s for each call.
- Known limits: the 3B model misses many sentences, can put one under the wrong topic, and the quotes read choppy. The summary does not claim to be complete.

## Loading and errors

- On the first load, the page says so ("Searching your notes…", "Loading the timeline…", "Loading your
  latest entries…"). A later refresh is silent: the old list or chart stays until the new one arrives. The
  button that started it is disabled, so a double click sends nothing twice.
- A failed load says what probably went wrong and has a **Try again** button that sends the same request.
  Notes, body parts, the timeline and the counts on the right fail separately: one failing never hides the others.
- Empty is not an error: "No notes or documents match this search." or "No entries yet. Add one with New entry." on the Search page,
  "No notes yet. Write your first one above." on New entry, and a **Write your first note** button on Your progress.
- If the body part list fails to refresh after it loaded once, the old list stays and the page says it may
  be out of date; only a failed first load leaves the dropdown with just "Any".

## Decisions

| Choice                               | Instead of                     | Trade-off                                                                 |
| ------------------------------------ | ------------------------------ | ------------------------------------------------------------------------- |
| Plain SQL filters                    | The agent's searchNotes        | Exact and instant; you set the filters yourself instead of typing a sentence |
| Project 3's search with MiniLM       | Plain vector ranking           | Finds keyword matches and orders better; slower (MiniLM), first search loads it |
| Cutoff on MiniLM's score             | No cutoff                      | Nonsense lists nothing; a weak real match can be hidden, so the cutoff is set low |
| Best chunk per note                  | Whole-note vectors             | A long note ranks by its most relevant part                               |
