# Benchmark: six ways to answer from the journal

Project 4.1, step 1, "Compare the options on your data". This page records what was run and what came out.
It does not choose: that is the next sub-step ("Choose and justify").

Every number per run, per kind of question: [benchmark-results.md](benchmark-results.md) (generated from the
saved results by `app.redesign.benchmark`, so it can't drift from them). The tables below are copied from it.

## What was compared

| Option | What goes to the model | Model calls per question |
| --- | --- | --- |
| rag | the 5 closest chunks by vector search, only those scoring 0.65 or more (what the agent's notes tool used when this was run) | 1 (0 when nothing passes the cutoff) |
| rag-best | the 5 chunks from Project 3's chosen search: BM25 + vector fused 0.3 / 0.7, MiniLM reranks 20 to 5, no cutoff | 1 |
| cag | every note, oldest first, with `num_ctx` set so nothing is cut | 1 |
| sql | the model writes a SELECT on the journal, code runs it, the model answers from the rows | 2 (3 with the one retry) |
| summary | every note, plus a per-injury summary (dates, counts, pain levels) worked out in code from the saved fields | 1 |
| combo | one call picks rag-best or cag for the question (like the agent picking a tool), then that one answers | 2 |

The answer prompt is the same for all six: only what goes in the context changes.

## Setup

- **Data:** 80 synthetic notes (January 2021 to December 2022, about 5,800 tokens), written by hand to look
  like real ones, saved through the real ingest (extraction, chunks, embeddings) under the user `synthetic`.
  Fake, so the answers can be printed and committed. Your real notes were never read.
- **True fields:** the same notes under `synthetic-truth` with their correct date, body part and pain level,
  as if extraction were perfect. Used to see whether better extraction would change the result.
- **Questions:** 66 in [`eval/redesign/golden.json`](../../eval/redesign/golden.json), by kind: value 18,
  advice 13, count 10, date 10, none 5 (the answer isn't in the notes), trend 5, aggregate 3, quote 2.
  - **Not Project 3's golden set.** That one checks which note a search finds, on the 20 notes of the user
    `eval`. This step needs answers to judge, over years of notes, so the 66 questions were written for the 80
    synthetic notes, each with its right answer.
- **Scoring:** keyword match. Every answer must contain the expected words, and none of the forbidden ones
  ("three times ... and once" is not 3). Generous: an answer can pass with the right words for the wrong
  reason.
- **SQL safety:** the model's query runs as a database role that can read only a temporary copy of the
  chosen user's rows, in a transaction that is always rolled back. A query naming the real notes fails with
  "permission denied", however the name is spelled.
- **Model:** qwen2.5:3b (the app's model) unless the run says 7B. Temperature 0. Each reply capped at
  512 tokens, 120 s timeout.

## Results (3B unless marked; 66 questions)

| Option | Fields | Right | Avg time | Calls | Tokens per question |
| --- | --- | --- | --- | --- | --- |
| combo | extracted | **49 (74%)** | 3.3 s | 2.0 | ~1,170 |
| rag-best | extracted | 47 (71%) | 1.7 s | 1.0 | ~390 |
| cag | extracted | 46 (70%) | 1.4 s | 1.0 | ~5,870 |
| cag, **7B** | extracted | 51 (77%), about 46 after checking by hand | 1.8 s | 1.0 | ~5,870 |
| summary | extracted | 42 (64%) | 5.5 s | 1.0 | ~7,540 |
| summary | true | 41 (62%) | 5.2 s | 1.0 | ~6,830 |
| rag (then) | extracted | 41 (62%) | 1.1 s | 0.8 | ~270 |
| sql, fixed prompt | extracted | 17 (26%) | 2.3 s | 2.0 | ~305 |
| sql, fixed prompt | true | 18 (27%) | 2.3 s | 2.0 | ~303 |
| sql, first prompt | extracted | 10 (15%) | 2.2 s | 2.0 | ~260 |

Times are on a laptop and include the first question of each run, which is slow: cag and summary load the
whole journal into the model (about 15 s on 3B, 32 s on 7B), rag-best loads MiniLM (about 10 s). After that,
Ollama reuses what it loaded.

Best per kind of question (right / asked):

| Kind | Best | Next |
| --- | --- | --- |
| date (10) | rag 10 | cag 7B 8, rag-best 8, combo 8 |
| value (18) | cag 15 (7B: 15) | rag-best 13, summary 13, combo 13 |
| advice (13) | cag 12 (7B: 13) | summary 11, combo 11 |
| trend (5) | rag-best 5, combo 5 | cag 4, summary 4 |
| none (5) | rag-best 5, combo 5, sql first prompt 5* | the rest 4 |
| quote (2) | every option but sql: 2 | sql 0 |
| count (10) | cag 7B 6 | rag-best 5, combo 5 |
| aggregate (3) | sql fixed prompt 1, summary 1 | everything else 0 |

\*The first sql prompt answered "could not find" to almost everything, so it passed every "none" question.

## What the numbers show

- **The search then in use lost answers.** Project 3's chosen search (rag-best) gets 6 more right than the plain
  vector search with the 0.65 cutoff, with the same model and prompt. When this was run, Project 3 had measured this
  search but it was not connected to the app: `app/agent/tools.py`, `app/ask_notes/answer.py` and
  `app/ask_notes/router.py` all called the plain `retrieve()`. Since Project 4.1, askNotes (`answer.py`) and
  the journal search use it through `best_search.py`; the `searchNotes` tool in `tools.py` still calls `retrieve()`.
- **rag-best and cag are level.** 47 and 46 out of 66 is one question apart. cag sends 15 times the tokens (~5,870 against ~390),
  and its prompt grows with every note: at about 311 tokens a month (a projection from the journal's note dates: dated notes only, see
  [data-measurements.md](data-measurements.md)), it reaches the 32,768-token context in about 7 to 8 years. rag-best sends the same ~390 tokens whatever the journal
  size.
- **The combination is 2 questions ahead of rag-best,** for twice the time and a second call. The router sent
  only 8 of 66 questions to cag. Its prompt was written after seeing which option won which kind, so the gain
  is optimistic.
- **Perfect fields barely matter.** sql went from 17 to 18, summary from 42 to 41. Better extraction doesn't
  change the comparison.
- **SQL written by the 3B model doesn't work.** It searches whole phrases in the text ("%jam my finger%"),
  finds nothing and answers "could not find". With perfect fields, "how many times did I hurt my lower back"
  came out as 9: it counted notes, not injuries (the right answer is 3).
- **Nothing gets counts and averages right.** count is at most 6 of 10 (7B), aggregate at most 1 of 3. Even
  with the correct per-injury counts in the prompt (summary on true fields), the 3B model got 4 of 10 counts.
- **A bigger model helps less than a better search.** 7B on cag is about 46 right once the keyword scorer's
  false passes are checked by hand, the same as 3B on cag; rag-best gets 47 on 3B.

## Limits

- One run each, 66 questions: a difference of 1 or 2 questions is noise.
- Keyword scoring passes some wrong answers (5 found by hand in the 7B run). The other runs weren't checked by
  hand.
- The questions were written with the notes, before any run. The router prompt was written after seeing the
  results, which favours the combination.
- Synthetic notes: written to look like the real journal (traps included: missing dates, pain in words only,
  two body parts in one note), but they are not it.
- rag, cag (3B and 7B) and the first sql run were run before the 512-token cap was added.

## Run it again

```bash
uv run --env-file .env.eval python -m app.redesign.synthetic            # save the 80 notes through ingest
uv run --env-file .env.eval python -m app.redesign.synthetic --truth    # the same notes with their true fields
uv run --env-file .env.eval python -m app.redesign.compare --only rag,rag-best,cag,sql,summary,combo
uv run --env-file .env.eval python -m app.redesign.compare --only sql,summary --user synthetic-truth
ollama pull qwen2.5:7b                                                # once: the setup only pulls 3B
uv run --env-file .env.eval python -m app.redesign.compare --only cag --model qwen2.5:7b
uv run python -m app.redesign.benchmark                            # rebuild benchmark-results.md
```
