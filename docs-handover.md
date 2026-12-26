# Handover: search quality (2026-12-26)

Branch `feat/truth-test` (PR #302), checkout `/Users/sabrahermassi/Projects/injury-journal-ai-agent`. Nothing below is committed.

## What changed

- **Measure search on its own:** `app/agent/search_run.py`, `eval/truth/passages.json` (47 questions, 65 facts), `tests/agent/test_search_run.py`, and a section in `docs/agent/README.md`.
- **Tried and undone:** adding passages from a search without the question's date; 86% to 87% and one more true answer, but the PDF golden set refused more.
- **Tried and undone:** a follow-up search change in `app/agent/agent.py`; it fixed nothing and used a word list.

## Numbers

Measured with the date change, which is now removed:

| Measure | Before | With the change |
|---|---|---|
| Right passage given to the model | 86% | 87% |
| Right passage in the top 5 | 76% | 76% |
| Truth test, true answers | 32 of 60 | 33 of 60 (#9 better, none worse, 3 runs) |
| PDF golden, answerable wrongly refused | 2 (and 1 error) | 4 (`q03`, `q04` among them), 0 errors |
| Agent golden: tool choice, correct refusals | 21/29, 4/5 | 21/29, 4/5 |

- The code is back to the "Before" column; only the measuring tool is left.

## Still failing in search

- **Ranked too low:** #13, #15, #43, #46.
- **Different words from the document:** #37 ("break my arm" against "distal radius fracture").
- **Follow-ups:** #44, #45 (not searched, or the passage ranks too low).
- **#51:** "July 2024" hides the January 2025 summary that names the other wrist.

## Next step

1. Nothing is required for search.
2. If search work goes on, try on `search_run`: more than 5 passages, a limit per document, dropping the wrong side, rewording into document words (all untested).

## For you to decide

- #13: a second real appointment also answers it; which answers count?
- #14: should "lumbar" count where the test wants "back"? The questions are locked.
- Commit: the branch also holds uncommitted work from before this session (`retrieve.py`, `answer.py`, `questions.json` and its hash, `truth_trace.py`, result files).

# Debugging the failures (latest, use this over the older notes above)

## Where the 26 failures break

Trace file: `eval/truth/results/trace-2026-12-26T03-58-56.json`, from truth run `truth-2026-12-26T03-06-47.json` (33 of 60 true, made with the date change that is now removed; the trace itself used the current code).

| Where it breaks | Questions | Count |
|---|---|---|
| Search didn't bring it | #13, 37, 43, 45 | 4 |
| Model had it, answered badly | #3, 11, 14, 15, 19, 24, 26, 36, 46, 47, 48, 49, 51, 52 | 14 |
| Wrong tool | #33, 44, 50 | 3 |
| Good askNotes result lost afterwards | #18, 27 | 2 |
| Off-topic quote accepted | #20, 35 | 2 |
| Labelled "text not saved" (wrong label, see below) | #34 | 1 |

The label is a guess from matching words. Reading each trace gave the reasons below.

## Why they failed (read by hand, use this one)

| Why | Questions | Count |
|---|---|---|
| Gave one thing when there were several, or two sources disagree | #3, 24, 34, 36, 47, 48, 49, 51 | 8 |
| Didn't search (wrong tool, or follow-up skipped) | #19, 33, 44, 45, 50 | 5 |
| Had the answer, gave up or used the wrong part | #11, 15, 46 | 3 |
| Search didn't bring the passage | #13, 37, 43 | 3 |
| Answer looks right, the test's wording marked it wrong | #14, 27, 35 | 3 |
| The app's own check rejected the model's reply | #18, 52 | 2 |
| Made up an answer about something not in the records | #20 | 1 |
| The model crashed (token repeat limit) | #26 | 1 |

- #34's text was saved and given to the model; it quoted only the introduction.
- #15 and #46 did get the right passage in this run.

## How to debug one

Open the trace file, find the number, read in order: `searched` (right question?), `passages` (answer there?), `replies` (what the model said), `retries` (did a check reject it?). The first that looks wrong is the bug.

Example #49: the question was searched as asked, both "six weeks" and "four weeks" were in the passages, the model quoted only "six weeks".

## The loop

1. Write one line of "why" per failure.
2. Take the reason with the most failures.
3. Change one general thing (no hand-written word lists).
4. Run the truth test.
5. More true answers and nothing else broken: keep. Otherwise undo.

First candidate (untested): one change so the model lists everything it finds, including disagreements (8 failures).

## Commands (from the repo root)

```bash
uv run --env-file .env.eval python -m app.agent.truth_run --email <your eval account>
uv run --env-file .env.eval python -m app.agent.truth_trace --email <your eval account> --results <truth result file>
uv run --env-file .env.eval python -m app.agent.search_run --email <your eval account>
```

- `truth_run.py` was already in the code; `truth_trace.py` was there but never committed; `search_run.py` is new and uncommitted.
- The name for this work: error analysis (failure attribution, component-wise evaluation); search alone is retrieval evaluation, recall@k.

## Marking short correct answers

The test only checks that certain words are in the answer:

| # | Test wants | Answer said |
|---|---|---|
| 14 | "back" | "lumbar issues ... September 2024" (also wrongly says the pain started in March 2024) |
| 27 | "12 mm" or "12mm" | "12 millimeters" |
| 35 | "no date", "not dated" | "the date is unknown ... no specific date provided" |

- The owner's decision: short correct answers should count as correct.
- Proposed, not built: keep the word check, ask a model "does this mean the same as the true answer?" only for answers marked wrong, and list those as "check this" for the owner to confirm. Test on the 26 failures: it should flag #27 and #35 and reject #37 and #49.
- Adding wordings to `eval/truth/questions.json` instead fixes only these three, and the questions are locked (ask first).
- The next session has suggested adding a smaller model. Pulling a new model needs the owner's OK first.

