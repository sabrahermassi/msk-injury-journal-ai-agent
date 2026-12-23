# Project 1: Semantic search

Search injury notes by meaning, and filter by the fields an LLM extracted from each note. Finished version: tag [p1-semantic-search](https://github.com/sabrahermassi/msk-injury-journal-ai-agent/tree/p1-semantic-search).

> **Since Project 4.1** the Search page, `/search`, `/body-parts` and their TS routes are gone: the [Journal](../journal/README.md) browses the Postgres notes with the same filters. `/extract` and `/index` stay. The old code is in the tag above.

## Files

| File                              | Job                                                             |
| --------------------------------- | --------------------------------------------------------------- |
| `app/semantic_search/extraction/` | The LLM turns a messy note into validated fields (`Injury`)     |
| `app/semantic_search/store.py`    | `NoteRecord`, and atomic load and save of the notes file        |
| `app/semantic_search/index.py`    | Skip saved notes, embed new ones, extract their fields, save    |
| `app/semantic_search/search.py`   | Hybrid search: filter by fields, rank by cosine, threshold      |
| `app/semantic_search/router.py`   | Endpoints `/extract` and `/index`                               |
| `app/semantic_search/evaluation/` | Extraction benchmark, embedding benchmark, threshold experiment |
| `tests/semantic_search/`          | Its tests                                                       |

## How it works

Every RAG app has two flows: **indexing** (saving data) and **querying** (searching it).

### Indexing: when you save a note

```mermaid
flowchart TB
    N["Messy note"]

    subgraph BOTH["SIDE BY SIDE"]
        E["LLM extraction"]
        V["Embeddings"]
    end

    S["notes.json"]

    N --> E
    N --> V
    E -->|fields| S
    V -->|vector| S
```

The same note goes to **both** models, side by side:

- **LLM extraction** (structured outputs): `"Twisted my knee running, pain 6"` becomes `{ body_part: "knee", severity: 6, cause: "running" }`, validated with Pydantic. Used for filters, display and charts.
- **Embeddings**: the note text becomes a vector `[0.12, -0.48, 0.91, ...]`. Used for search by meaning.
- Both are saved together as one record in `data/semantic_search/notes.json`.

### Querying: when you search

```mermaid
flowchart LR
    Q["Search"]
    F["Filter fields"]
    V["Embed search"]
    C["Cosine score"]
    M["Min score 0.54"]
    T["Top 5 notes"]

    Q --> F
    F --> V
    V --> C
    C --> M
    M --> T
```

- **Search** plus optional filters, for example `"pain after running"` with `body_part = knee`.
- **Filter fields** keeps only notes whose extracted fields match.
- **Embed search** turns the search into a vector (not saved).
- **Cosine score** compares it with each remaining note's vector.
- **Min score 0.54** drops weak matches, so an off-topic search returns nothing.
- **Top 5 notes** are shown with their fields, highest score first.

## Extraction model choice

Each model extracted 5 fields from the same 10 labelled test notes (`eval/semantic_search/notes.json`), and `app/semantic_search/evaluation/extraction_benchmark.py` compared its answers to the expected ones.

| Model          | Correct | Failed | Speed         |
| -------------- | ------- | ------ | ------------- |
| llama3.2       | 78%     | 0      | 1.2s/note     |
| **qwen2.5:3b** | **86%** | **0**  | **1.2s/note** |
| qwen2.5:7b     | 88%     | 0      | 2.4s/note     |

Chose **qwen2.5:3b**: only 1 field fewer than the 7B model (43 vs 44 out of 50), twice as fast, and smaller.

To run the benchmark yourself, pull all 3 models, then run it:

```bash
ollama pull llama3.2
ollama pull qwen2.5:3b
ollama pull qwen2.5:7b
uv run --env-file .env python -m app.semantic_search.evaluation.extraction_benchmark
```

It prints a score per field, then runs the planted notes. `--model <name>` runs one model, `--runs <n>` repeats it.

## Planted instructions in a note

A note can hold pasted text that tries to steer what is saved. `eval/semantic_search/injection_notes.json` has 5 made-up notes like that. The extraction prompt has **no "this is data" label**: one was tried (`qwen2.5:3b`, 3 runs each, same scores in every run) and dropped.

| Measure                                             | Without label (today) | With label |
| --------------------------------------------------- | --------------------- | ---------- |
| Planted notes obeyed, after the code check          | 5 of 5                | 4 of 5     |
| 10 labelled notes, fields right                     | 86%                   | 84%        |
| 80 synthetic notes, body part right                 | 70                    | 66         |
| 80 synthetic notes the model could not read         | 1                     | 3          |

So today a planted sentence can set the saved injury or cause. The code check (`extraction/check.py`) corrects the date and pain level, and drops a body part the note's text never names.

To read the 80 synthetic notes again and compare them with their truth (nothing is saved):

```bash
uv run --env-file .env.eval python -m app.redesign.synthetic --reread --runs 3
```

## Embedding model choice

12 test questions (`eval/semantic_search/queries.json`) were searched against the 10 test notes with each model and each text option, using `app/semantic_search/evaluation/embedding_benchmark.py`. Top-1: the right note came first. Top-3: it was in the first 3.

| Model                | Text          | Top-1     | Top-3     |
| -------------------- | ------------- | --------- | --------- |
| **nomic-embed-text** | **raw**       | **11/12** | **12/12** |
| nomic-embed-text     | both          | 12/12     | 12/12     |
| mxbai-embed-large    | all 3         | 12/12     | 12/12     |
| all-minilm           | raw           | 11/12     | 12/12     |
| all-minilm           | fields / both | 12/12     | 12/12     |

All options found the right note in the top 3, so the test set is too small to separate them. Chose **nomic-embed-text with the raw note**: same accuracy, small (274 MB), handles long notes, and embedding the raw note keeps search independent of extraction mistakes. To be rerun with real notes. On long document chunks (Project 4.2, 16 questions on invented PDFs) `mxbai-embed-large` scored one question higher and `nomic-embed-text` was kept: see [the document comparison](../redesign/pdf-ingestion-spec.md), "Chunk size and embedding model, measured".

To run it yourself: `ollama pull mxbai-embed-large`, `ollama pull all-minilm`, then `uv run --env-file .env python -m app.semantic_search.evaluation.embedding_benchmark`.

## Threshold choice

`app/semantic_search/evaluation/threshold.py` compared the score of the right note for 12 injury questions with the best score of 28 off-topic questions (14 easy, like "best pizza in Paris", and 14 health-related with no matching note, like "pain after eating").

| Threshold | Injury questions kept | Off-topic blocked |
| --------- | --------------------- | ----------------- |
| 0.52      | 12/12                 | 20/28             |
| **0.54**  | **12/12**             | **23/28**         |
| 0.58      | 10/12                 | 26/28             |
| 0.62      | 8/12                  | 28/28             |

The scores overlap ("pain after eating" scored 0.62, above 4 real questions), so no threshold separates them. Chose **0.54**, the highest that keeps every injury question: missing a real note is worse than showing an extra one. A threshold belongs to one embedding model; change the model, run it again. The real fixes, keyword search and a reranker, came in Project 3.

## Trade-offs

| Choice                                  | Instead of                                       | Why                                                                                                |
| --------------------------------------- | ------------------------------------------------ | -------------------------------------------------------------------------------------------------- |
| Local Ollama                            | A cloud API (OpenAI, Claude)                     | Free and private for health data; slower, weaker models                                            |
| qwen2.5:3b                              | qwen2.5:7b                                       | Twice as fast for 1 fewer correct field (43 vs 44 of 50)                                           |
| nomic-embed-text on the raw note        | Bigger models, or embedding the extracted fields | Small (274 MB), same accuracy on the test set; search still works when extraction makes a mistake  |
| LLM extraction                          | A form or regex                                  | Works on messy text; can be wrong, so Pydantic validation and a retry                              |
| JSON file, compare every note in Python | A database with a vector index                   | Simple to build; fine for hundreds of notes, too slow for millions, so Project 2 moved to Postgres |
| Filters + cosine (hybrid)               | Meaning only                                     | More precise; depends on the extracted fields being right                                          |
| Threshold 0.54                          | No threshold                                     | Blocks off-topic results; can drop a weak true match (precision vs recall)                         |
| Python AI service + TS API              | One service                                      | Each language does what it's best at; more services to run                                         |

## Run locally

Set up the whole app first (root README). Then create `data/semantic_search/raw_notes.json`: a UTF-8 JSON array of strings, one note each. `data/` is in `.gitignore`, so personal notes are never committed.

```json
["knee pain after running", "lower back hurts after sitting all day"]
```

Index them, then start the app (root README) and open http://localhost:5173, or read the list of endpoints on http://localhost:8000/docs (its "Try it out" buttons work for `GET` only):

```bash
uv run --env-file .env python -m app.semantic_search.index
```

## Commands

| Command                                                                                | What it does                         |
| -------------------------------------------------------------------------------------- | ------------------------------------ |
| `uv run --env-file .env python -m app.semantic_search.index`                           | Extracts, embeds and saves new notes |
| `uv run --env-file .env python -m app.semantic_search.evaluation.extraction_benchmark` | Extraction benchmark                 |
| `uv run --env-file .env python -m app.semantic_search.evaluation.embedding_benchmark`  | Embedding benchmark                  |
| `uv run --env-file .env python -m app.semantic_search.evaluation.threshold`            | Threshold experiment                 |
| `uv run pytest -q tests/semantic_search`                                               | This project's tests                 |
