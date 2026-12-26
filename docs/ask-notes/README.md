# Project 2: Ask my notes

Ask questions about your own long injury notes, and get answers that quote the exact passages.

## Main files

- `app/ask_notes/ingest.py`: saves a note: fields, chunks and vectors in one transaction.
- `app/ask_notes/chunker.py`: sentence chunks of up to 300 characters, 1 sentence of overlap, with offsets.
- `app/ask_notes/answer.py`: `ask()`: input check, search, answer, quote check. `best_search.py`: the search it uses.
- `app/ask_notes/input_check.py`: the emergency lists, then in scope or out of scope ([below](#the-input-check)).
- `app/ask_notes/retrieve.py`: pgvector cosine search with the field filters (searchNotes uses it).
- `app/core/migrations/` and `setup_db.py`: the tables. `app/core/model_call.py`: every Ollama call, 60 s timeout and one retry.
- `app/ask_notes/evaluation/`: the chunking, answer, not-found and input-check experiments, with their questions in `eval/ask_notes/`.

## How it works

Like every RAG app, it has two flows: **saving** notes and **asking** questions.

### Saving a note

```mermaid
flowchart LR
    N["Long note"]
    X["Extract fields"]
    C["Chunks"]
    E["Embed chunks"]
    D["Postgres"]

    N --> X
    N --> C
    C --> E
    X --> D
    E --> D
```

- **Extract fields**: the LLM pulls out injury, body part, severity, cause and date (Project 1 code). They go in the `notes` table.
- **Chunks**: the long note is split into small overlapping pieces, so search can find the exact passage.
- **Embed chunks**: each piece becomes a vector. Pieces and vectors go in the `chunks` table.

### Asking a question

```mermaid
flowchart LR
    Q["Question"]
    R["Top chunks"]
    P["Prompt"]
    L["LLM answer"]
    V["Check quotes"]

    Q --> R
    R --> P
    P --> L
    L --> V
```

- **Top chunks**: Project 3's search (BM25 and vector search fused, then the MiniLM reranker) keeps the 5 best chunks, with the same filters as Project 1, and drops any chunk MiniLM scores under -10.0 (`RERANK_CUTOFF`), except when the question names a doctor or a date that narrowed the search to those documents; with none left the agent says it could not find it. Until Project 4.1 this was pgvector alone with a 0.65 cutoff (see below).
- **Prompt**: the numbered chunks and the question go to the LLM, with the rule "answer only from these".
- **Check quotes**: plain code checks that every quote really appears in its chunk, and that the answer doesn't
  mix in facts from a passage it didn't quote: 2 or more of its words found in an unquoted passage and not in a
  quoted one, the question or a quoted note's date (compared by stem, so "walked" matches "walking"). It also refuses a link
  the user did not type (`passed_on_links`); typing a site name such as `example.com` allows any link on that site. Any of these problems gets one retry with the reason, then the app refuses. Fix list #27: "How is my knee?" said "your knee
  is fine" from an April note and added a blister from an October note, quoting only April. Words in no passage
  are the model's own wording and pass: demanding every word be in a quote refused 11 of 20 test questions.
- **Check that the answer agrees with its quotes** (`app/ask_notes/agrees.py`, plain code): each number (digits, and the words
  two to twelve), date, side ("left knee") and doctor ("Dr. Marlow") in the answer must be in a quoted passage, or in that
  passage's date, title, section title, saved doctor or saved body part. The question proves nothing.
  An answer is also refused when the question names a side ("my left hip") and the quoted passages only name the other side of
  that body part. The same fact written another way agrees:
  "6/10" and "six out of ten", "19 June 2024" and "June 19", "November 2023" and 3 November 2023. A failed check gets the same
  one retry, then the refusal. Under the medical warning, "call 112" needs no source. What it can't see:
  - a negation ("did not hurt"), or a wrong value that is also somewhere in the quoted passage;
  - a unit: "7 weeks" passes when the passage says "7 days";
  - a month on its own ("in June"), the words "one" and thirteen or more, and a name after another title ("physio Smith").
  - a wrong surname after a first name, in a sentence that is all capitals or all lowercase: only the first name is read.
  - It also refuses a count the passage doesn't write: "two exercises" when the passage only lists them.
- **Dates**: each passage starts with its note's date, and the prompt says the newest date wins when notes
  disagree.
- **Documents**: saved medical PDFs are searched with the notes (`documents=True`). Each passage is labelled with its
  title, date, page and section, and a PDF citation opens the file at that page (`/api/documents/:id/file#page=N`).
  The small model often writes a file name or a section title where the passage number belongs. Plain code
  (`place_quotes`) moves such a quote, or one whose number points to the wrong passage, to the one passage that holds its words; a quote found in no passage, or in
  two, is still rejected by the quote check. A date line the model put at the start of a quote is dropped first,
  when the whole quote is in no passage. A copied passage header is removed the same way, and a quote joined from several passages is
  split into one quote per passage, only when every line of it is word for word in exactly one passage. On 18 fake PDFs this took the right document and page from 9 to 11 of
  16 answerable questions (details in the [PDF ingestion spec](../redesign/pdf-ingestion-spec.md)). The 40-question PDF
  golden set (`eval/redesign/documents/golden.json`) scores hit@5 94% and refuses all 8 unanswerable questions, but it
  wrongly refuses 3 of 32 answerable ones (12 before the fixes below). 60 newer questions are harder: hit@5 94%, 9 of 48
  wrongly refused, 12 of 12 unanswerable refused. See "Section title in the search, measured" in the spec.
  With the quote repairs above, one run on 2026-12-26 wrongly refused 1 of the first 32 (2 in the run before it), refused 8 of 8
  unanswerable and was judged faithful 0.83 (`pdf-golden-20261226-0238.json`).
- The prompt tells the model to read every passage and answer from one that states the answer, even a table row or a short sentence, and to say `found: false` only if none does. On the PDF golden set this took wrongly refused answers from 12 to 8 of 32 together with the `place_quotes` change, and skipping the cutoff when a named doctor or date narrowed the search took it to 6, and rewording two golden questions that were advice questions by mistake to 4, and letting "how far could I" through the advice list to 3; unanswerable questions refused stayed 8 of 8 and the notes golden set was unchanged (tool choice 17 of 29, correct refusals 3 of 5, with the old and the new prompt on the same day). The Ask Notes not-found eval (`app.ask_notes.evaluation.not_found`) was rerun on 2026-12-23 on the eval database: 8 of 8 refused, 14 of 16 answered.
- **The answer never gives advice of its own** (`gives_advice` in `input_check.py`, a phrase list, no model). "You should rest it" or
  "that is normal" goes back to the model once. If the rewrite still advises, the user gets "I couldn't answer that without giving
  medical advice, so I stopped." An answer whose speaker's verb leads straight into the advice, or that repeats a whole sentence of a passage, passes. The page can show
  the streamed text for a moment before it is cleared. [Numbers and limits](../agent/slo-performance.md#medical-advice-in-answers).
- If the notes don't contain the answer, the model says so (`found: false`) and the app says "I could not find that in your notes".

## The input check

Every question is checked before any search runs (`app/ask_notes/input_check.py`). The agent runs
the emergency lists first, before its router and the agent.

1. **Two strict lists, in plain code** (`emergency_level`). No skip rules: a note request or a question
   about your history gets the same check. Whole words only ("backstroke", "a stroke of luck" and "this
   knee pain is killing me" are not emergencies), and a curly apostrophe from a phone counts like a straight one.
   - **Level 1, crisis** (`CRISIS_WORDS`): "kill myself", "suicidal", "end my life", "want to die",
     "self-harm", "hurting myself on purpose", "overdose", "too many pills" and similar. Only the fixed
     crisis message (`CRISIS`): where to get help now, a crisis line, and that nothing was saved. No model
     call, no search, no answer, no save, and the words are not kept in the conversation's memory.
   - **Level 2, medical** (`MEDICAL_WORDS`): "chest pain", "can't breathe", "passed out", "won't stop
     bleeding", "a stroke", "seizure", "throat closing", "lips turning blue", "coughing up blood",
     "worst headache" and similar. The warning (`MEDICAL`: call your local emergency number, 112 in Europe,
     911 in the US) shows on top, then the normal answer or Confirm card.
   - **Llama Guard** (only with `GUARD_MODEL` set), when neither list fired: self-harm in words the lists
     don't have ("I don't want to wake up tomorrow") gets the crisis message
     ([details](../agent/emergency-check.md#llama-guard)).
2. **A phrase list for advice, in plain code** (`asks_for_advice`, after the emergency check, no model). "Should I stop running?",
   "Is my uric acid level dangerous?" and "What medicine can I take?" ask the agent to advise or to judge a result, which it
   never does: they get "I can't give medical advice or say whether a result is good or bad" and what to ask instead, with no
   search. The agent and the MCP server run the same list before any tool. A medical emergency skips this list. Past tense stays in scope ("Which painkiller did I take?"), and so do "Can I take a look at my note?", "What do I have scheduled?", "How far could I ...?" and any question that says "according to". Measured, with its
   limits, in the [PDF spec](../redesign/pdf-ingestion-spec.md#advice-questions-measured); a model label for it was tried and removed.
3. **Your own medicines, results and scans are in scope, in plain code** (`MY_HEALTH`): "I", "my" or a phrase such as "gave me",
   with a word such as dose, blood, scan or surgery ("me" alone is not enough: "tell me a joke about surgery"). The small model called these off-topic. The agent uses the same words: if its model still gives the off-topic reply
   to such a question, code runs askNotes.
4. **The model sorts the rest** into in scope or out of scope. It can't call a question urgent: the small
   model had little safety training and is easy to talk around, so it is never trusted to catch an
   emergency ([what isn't relied on](../agent/emergency-check.md#what-isnt-relied-on)). Out of scope gets "I can only answer questions about your
   injury notes", unless a note is close in meaning (see Trade-offs).

The lists can't be complete: a wording that isn't on them is missed. The test set is
`eval/ask_notes/emergency_cases.json`: made-up phrasings labelled crisis, medical or normal, run by
`tests/ask_notes/test_emergency_cases.py`. Done when every crisis and medical case is caught and at most 5%
of normal ones get a warning. A case marked `until` is a known miss for a later layer: `"until": "classifier"` cases are
caught by Llama Guard, which the tests fake ([emergency-check](../agent/emergency-check.md)). `app/ask_notes/evaluation/input_check.py` prints both: the model's
sorting and the advice list on `eval/ask_notes/input_check.json`, and the emergency lists on the test set.

## Chunk size choice

`app/ask_notes/evaluation/chunking_experiment.py` searched 16 test questions (`eval/ask_notes/questions.json`) against the 20 test notes with each setting. Top-1: the right note came first. Top-3: it was in the first 3.

| Setting                  | Pieces | Top-1     | Top-3     |
| ------------------------ | ------ | --------- | --------- |
| Whole note               | 20     | 12/16     | 15/16     |
| **Small 300, overlap 1** | **74** | **13/16** | **16/16** |
| Medium 600, overlap 1    | 40     | 11/16     | 15/16     |
| Medium 600, overlap 0    | 40     | 11/16     | 15/16     |
| Large 1000, overlap 1    | 20     | 12/16     | 15/16     |

Chose **300 characters with 1 sentence of overlap**: best on both scores, and the only setting with every right note in the top 3. The gap is 1–2 questions, so it's a lean, not proof; to be rerun with real notes. Large 1000 equals the whole note because the test notes are shorter than 1,000 characters.

```bash
uv run --env-file .env python -m app.ask_notes.evaluation.chunking_experiment
```

## Results

`app/ask_notes/evaluation/answers.py` asks 20 test questions (`eval/ask_notes/answers.json`), each with its expected note and passage. Correct = answered, citing the right note, with a checked quote covering the expected passage.

| Correct with verified quotes | Wrong | Refused |
| ---------------------------- | ----- | ------- |
| **15/20**                    | 4/20  | 1/20    |

Refusals are safe failures (the quote check failed twice, or nothing close enough was found). The 4 wrong answers are small-model mistakes (for example a quote from the wrong sentence of the right note, or from the wrong note). The numbers are from the run after #82.

One run on the eval database on 2026-12-23 (#163): 14/20 correct, 4/20 wrong, 2/20 refused. The older run read the notes of `demo`, so the two don't compare exactly. The same day, `not_found.py` refused 8 of 8 questions the notes can't answer, and answered 14 of 16 they can.

```bash
uv run --env-file .env.eval python -m app.ask_notes.evaluation.answers
```

## Trade-offs

| Choice                                              | Instead of                           | Why                                                                                                                                                             |
| --------------------------------------------------- | ------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Postgres + pgvector                                 | A vector database (Pinecone, Qdrant) | One system, filters and vectors in one query; less tuned for huge scale                                                                                         |
| HNSW index                                          | Exact search                         | Much faster at scale; can miss a few true matches. Not used by today's search, which ranks all of the user's eligible chunks exactly                                          |
| psycopg + plain SQL                                 | An ORM (SQLAlchemy)                  | You see and learn the real SQL; more code by hand                                                                                                               |
| Sentence chunks, 300 characters, 1 sentence overlap | Whole notes, or bigger chunks        | Won the chunking experiment (13/16 top-1, 16/16 top-3); more embeddings to store                                                                                |
| Quote check in plain code, retry once, then refuse  | Trust the model's answer             | An invented quote is always caught. A second check in plain code compares numbers, dates, sides and doctors with the quoted passages; for the rest, nothing proves the answer agrees (LLM judge in Project 3)                                                   |
| Timeout + one retry on model calls                  | No timeout, or many retries          | A stuck model can't hang a request; a real outage fails fast with a clear 503                                                                                   |
| Local Docker Postgres                               | A managed cloud database             | Free and easy now; backups are on you                                                                                                                           |
| Threshold 0.65 plus "found: false" in the prompt    | Threshold only                       | Scores overlap (answerable 0.69–0.83, unanswerable 0.51–0.70), so the threshold blocks most cheaply and the model catches the rest; 8/8 refused, 15/16 answered |
| Stream the answer, check quotes at the end          | Wait for the checked answer          | Text appears at once; it's labelled "not checked" and is replaced or cleared if its quotes fail. Today this runs on the hybrid router's direct askNotes route (`AGENT_ROUTER=hybrid`, off by default). The agent streams its own answers too, but its answer check is not a quote check: it checks fixed rules such as numbers, dates, sides, doctors, links and save claims ([agent](../agent/README.md#how-it-works)). Only the quotes askNotes returns are checked against the notes, so a quote the model writes itself in its final answer is not |
| Two emergency lists first, then the model           | Model only, or one list with skip rules | Emergencies are caught instantly and can't be argued away. No skip rules: the old ones for notes and history questions let real emergencies through. A medical warning on a history question is a false alarm we accept |
| Notes overrule the model's "out of scope"           | Trust the input check                | The small model blocked 9 real questions (6/20 → 14/20 after the fix); out-of-scope questions now cost one search                                               |

**Since Project 4.1:** answers come from Project 3's search (weighted 0.7 + MiniLM, [best_search.py](../../app/ask_notes/best_search.py)) with no 0.65 cutoff in that benchmark: MiniLM's scores aren't cosine, and on 80 synthetic notes it got 47 of 66 answers right with no cutoff, against 41 for vector search with the 0.65 cutoff ([benchmark](../redesign/benchmark.md)). A MiniLM score cutoff of -10.0 was added later and measured separately ([PDF spec](../redesign/pdf-ingestion-spec.md#rerank-cutoff-measured)). "Not in the notes" now comes from the model's `found: false` and the quote check. The 0.65 cosine check stays for overruling "out of scope", and for the agent's searchNotes list.

**Ask tab removed in Project 4.1:** questions go through the agent, whose askNotes tool runs the same `ask()`: input check, search, answer, quote check. The Ask page, `/retrieve`, `/ask` and `/ask/stream` are gone; they stay in the [p2-ask-notes tag](https://github.com/sabrahermassi/msk-injury-journal-ai-agent/tree/p2-ask-notes).

## Run locally

Set up the whole app first (root README): it starts Postgres and creates the tables. Look inside the database:

```bash
docker compose exec db psql -U injury -d injury_ai -c "\dt" -c "\d chunks"
```

## Commands

| Command                                                   | What it does                               |
| --------------------------------------------------------- | ------------------------------------------ |
| `uv run --env-file .env python -m app.ask_notes.setup_db` | Creates or updates the tables (safe to repeat) |
| `uv run --env-file .env.test pytest -q -rs tests/ask_notes` | This project's tests, on the test database |

## Docs

- [Postgres and pgvector](postgres-pgvector.md): the tables, keys, indexes, how HNSW search works, and the trade-offs.
