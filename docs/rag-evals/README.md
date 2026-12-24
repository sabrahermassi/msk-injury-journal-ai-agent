# Project 3: RAG evals

Measure how well the app finds the right passages in your notes, with numbers, then improve retrieval one technique at a time and keep only what the numbers support.

**Live demo:** https://ai-injury-journal-rag-evals.streamlit.app (see [deploy.md](deploy.md))

![Results chart: hit rate, MRR, faithfulness and answer relevance for each search mode](results.png)

The numbers behind the chart, and every step's numbers, are in [results.md](results.md).

## Main files

- `app/rag_evals/harness.py` and `compare.py`: run the golden set through one or more search modes and print the scores.
- `app/rag_evals/retrievers.py`: every search mode behind one `Retriever` interface (`search(question, top_k, filters)`, in `retriever.py`), so the harness never changes when a mode is added.
- `app/rag_evals/fusion.py`, `bm25.py`, `cross_encoder.py`: the parts of the chosen search. The app uses them through `app/ask_notes/best_search.py`.
- `app/rag_evals/judge.py`: the LLM judge. `ui.py`: the comparison page. `chart.py`: the results chart.
- `eval/rag_evals/golden.json`: the 80 golden questions. `eval/rag_evals/results/`: the saved runs (ids and numbers only).

## The chosen search

This is the search the app's askNotes tool uses since Project 4.1 (`app/ask_notes/best_search.py`).

```mermaid
flowchart LR
    Q["Question"]
    subgraph FUSE["Fuse 70/30"]
        K["BM25"]
        V["Vector"]
    end
    subgraph RERANK["Rerank"]
        M["MiniLM model"]
    end
    T["Top 5 chunks"]

    Q --> FUSE
    FUSE -->|top 20| RERANK
    RERANK --> T
```

- **Fuse**: BM25 (exact words) and vector search (meaning, nomic-embed-text in Ollama) each fetch 20 chunks; their scores are scaled to 0–1 and merged, 70% vector and 30% BM25, in plain code.
- **Rerank**: the MiniLM cross-encoder, a small model run locally by sentence-transformers (not Ollama), reads the question with each of the 20 chunks and keeps the best 5.

## How the evals work

```mermaid
flowchart LR
    G["Golden set"]
    R["Search mode"]
    S["Score top 5"]
    A["P2 answer"]
    J["LLM judge"]
    L["Query log"]

    G --> R
    R --> S
    R --> A
    A --> J
    S --> L
    J --> L
```

- **Golden set**: 80 questions over 20 test notes, each with the exact passages that should be found. Passages, not chunk ids, so the set survives re-chunking; a check makes sure every passage is in its note and fits inside one chunk. Four kinds: keyword (30), paraphrase (42), multi-note (4), and vague questions a date filter fixes (4). The test notes are saved under the user `eval`, so real notes never mix in.
- **Score top 5**, in plain code: **hit rate@5** (is a right chunk in the top 5?), **recall@5** (what share of the right passages is there?) and **MRR** (how high is the first right chunk: 1st = 1, 2nd = 0.5, missing = 0).
- **LLM judge** (qwen2.5:3b in Ollama, evals only, never on real questions): Project 2 answers from the top 5, then the judge splits the answer into claims and marks each supported or not. **Faithfulness** = every claim supported, decided in code. **Answer relevance** = the answer addresses the question. It catches what the quote check can't: a real quote next to an answer that contradicts it. You grade 5 answers by hand to check the judge: the first prompt agreed 5 of 10, the claim-by-claim one 10 of 10.
- **Query log**: every eval question writes a row with `feature = 'eval'`, the run, the case and the mode, so any run can be summed up in SQL ([query log](query-log.md)).
- **Comparison UI**: pick two saved runs and see, per question, what got fixed, what broke, and what moved up or down. "Broke" matters most: a mode that wins on average can still break questions that worked.

## The search techniques

In the app the same search also reads PDFs. For a PDF passage, BM25 and MiniLM also see its section title ([measured in the PDF spec](../redesign/pdf-ingestion-spec.md)); nothing changes for a note.

- **BM25**: ranks chunks by shared words, rare words counting more. Postgres stems the words; the formula is in plain Python. Strong on names, numbers and rare words; blind to synonyms ("sewn up" never matches "stitches").
- **Vector**: cosine similarity of embeddings. Strong on paraphrase; weak on exact rare terms and numbers.
- **Filters and threshold**: a filter (body part, severity, dates) shrinks the search before ranking, but a wrongly extracted field hides the right note. A threshold drops weak chunks, but too strict loses right ones; only cosine scores suit a fixed threshold.
- **Hybrid with RRF**: both searches fetch 20; each chunk scores `1 / (60 + rank)` per list. Ranks need no tuning, but RRF ignores how far ahead a chunk is.
- **Weighted fusion**: each list's scores scaled to 0–1, then `0.7 × vector + 0.3 × BM25`. Keeps the size of a lead; the weight is tuned on the same 80 questions, so it can overfit.
- **Rerankers**: read the question with each of the top 20 chunks and keep the best 5. The LLM reranker (qwen2.5:3b, one JSON reply) was slow and worse. The **MiniLM cross-encoder** (`ms-marco-MiniLM-L-6-v2`, about 22M parameters, local through sentence-transformers and PyTorch) won; bge (280M) was slower and no better.
- **Query rewriting**: the LLM rewrites the question, writes 3 more phrasings (multi-query), or writes a made-up answer passage to search with (HyDE). Measured on top of the chosen pipeline; nothing left to fix at 99%.

## Results

Each technique against the best baseline (vector), on the 80 golden questions, top 5. Every number comes from [results.md](results.md).

| Technique                         | Hit@5   | MRR      | Change vs vector               | Extra cost per question          | Kept? |
| --------------------------------- | ------- | -------- | ------------------------------ | -------------------------------- | ----- |
| BM25 (baseline)                   | 78%     | 0.64     | –                              | none (no model)                  | –     |
| Vector (baseline)                 | 90%     | 0.76     | –                              | 1 embedding                      | –     |
| Date filters (on BM25)            | 79%     | 0.65     | BM25 +1 point                  | none                             | no    |
| Hybrid (RRF)                      | 91%     | 0.73     | +1 point, MRR −0.03            | BM25 + vector                    | no    |
| Weighted fusion, 0.7 vector       | 94%     | 0.80     | +4 points, MRR +0.04           | BM25 + vector (about +18 ms)     | **yes** |
| + LLM rerank (qwen2.5:3b)         | 94%     | 0.69     | 0 points vs weighted, MRR −0.11 | 1 LLM call, about 8 s           | no    |
| + bge cross-encoder               | 94%     | 0.75     | 0 points vs weighted, MRR −0.05 | about 0.7 s                     | no    |
| **+ MiniLM cross-encoder**        | **99%** | **0.81** | **+9 points, MRR +0.05**       | about 0.1–0.2 s once loaded      | **yes** |
| + rewrite / multi-query / HyDE (best: multi-query) | 99% | 0.81 | 0 points vs MiniLM       | 1 LLM call (+ 4 searches), about 0.8 s | no |

| Answers (judge qwen2.5:3b, first 20 questions) | Faithfulness | Answer relevance | You and the judge agree |
| ---------------------------------------------- | ------------ | ---------------- | ----------------------- |
| Weighted 0.7 + MiniLM                          | 100% (16/16) | 80% (16/20)      | 10 of 10                |

**Can the judge be trusted?** It was checked on 20 answers about the made-up PDFs, 10 of them with one planted mistake (a wrong number, side, date or doctor, or an invented claim), and compared with the owner's marks (`eval/redesign/results/judge-check/`):

| Answers | The judge agrees with you |
| ------- | ------------------------- |
| Right   | 10 of 10                  |
| Wrong   | 9 of 10                   |

It missed 1 planted mistake, a wrong doctor's name, and rejected no right answer. The limit is 2 for each, so **faithfulness can stop a build** (#231). Three things to know: the mistakes were plain ones; 4 of the 20 marks were changed after Claude pointed out the planted mistake, so those are not independent; and the judge reads only the passages' text, not their section title, so it called the right answer to q30 ("The review is on 19 June 2024.") not faithful.

**Which techniques earned their complexity?** Only two: weighted fusion and the MiniLM reranker. Together they took hit@5 from 90% (vector alone) to 99%, 79 of 80 questions, and broke no question that worked before. Hybrid with RRF did not beat vector: it found one more question but ranked the right passage lower (MRR 0.73 against 0.76), because RRF gives BM25 an equal vote; weighting vector at 0.7 fixed that. I expected the LLM reranker and query rewriting to help, and neither did: the 3B chat model ranked worse than no reranker at about 8 s per question, and rewriting had nothing left to fix once search found 99%. The final setup is weighted fusion (0.7 vector) plus the MiniLM cross-encoder; I dropped RRF, date filters, the LLM reranker, bge and all three rewriting techniques.

## Trade-offs

| Choice                                               | Instead of                                  | Why                                                                                                         |
| ---------------------------------------------------- | ------------------------------------------- | ----------------------------------------------------------------------------------------------------------- |
| Query log in Postgres, ids and numbers only          | A log file, or logging the text             | Evals become one SQL query; no new tool. Nothing private is logged, so you can't read a question back later |
| Golden set by passage text, not chunk ids            | Chunk ids                                   | Survives re-chunking and re-ingesting; needs a check that each passage sits inside one chunk               |
| 80 hand-written questions on 20 test notes           | Real notes, or questions written by an LLM  | Safe to commit and share; small, so one question is 1.25 points: small differences can be noise            |
| BM25 in Postgres (stemming) + Python (scoring)       | A search engine (Elasticsearch), or `ts_rank` | No new service and you see the formula; scores every chunk each time, fine for one person's notes          |
| Weighted fusion (0.7 vector)                         | RRF (ranks)                                 | Beat RRF by 2 questions and 0.07 MRR; one weight to tune, picked on the same 80 questions, so the real gain may be a little smaller |
| MiniLM cross-encoder reranker                        | The LLM reranker, or the bigger bge         | 4 more questions found, about 0.1–0.2 s per question; costs a PyTorch install and a model download          |
| LLM judge with the same small model + 5 by hand      | Ragas, or a bigger judge                    | No new package or key; the first prompt failed (agreement 5 of 10), the claim-by-claim fix agreed 10 of 10. Only 20 keyword questions judged here; on 20 PDF answers it caught 9 of 10 planted mistakes |
| Demo reads saved results only                        | A live demo that searches                   | Safe and free online, no database or model; it shows past runs, not new questions                           |
| **Weighted 0.7 + MiniLM** (final retrieval setup)   | Vector alone (Project 2)                    | Hit@5 99% against 90%, MRR 0.81 against 0.76, 0 questions broke, about 0.2 s per question                    |

## What I would do next

- ~~**Use weighted 0.7 + MiniLM in the app itself.**~~ Done in Project 4.1: the agent's askNotes tool uses it ([best_search.py](../../app/ask_notes/best_search.py)), with its own score cutoff for MiniLM (`RERANK_CUTOFF`), skipped when a named doctor or date narrows the search. On 66 answer questions, measured before that cutoff, it got 47 right against 41 for vector search with the 0.65 cutoff ([benchmark](../redesign/benchmark.md)).
- **Improve the answer step.** With search at 99%, the 3B answer model is now the limit: it refuses 2 to 4 of 20 questions in every mode. Better search did not clearly give better answers.
- **Judge more, and different, questions.** In this project the judge saw only the first 20 questions, all keyword ones, no paraphrases. It does catch wrong facts (see "Can the judge be trusted?"), but only plain ones were tried.
- **Re-test query rewriting on long PDFs**, where questions and text use different words more often.

## Commands

| Command                                                         | What it does                                  |
| --------------------------------------------------------------- | --------------------------------------------- |
| `uv run --env-file .env python -m app.ask_notes.setup_db`       | Creates the tables, `query_log` included      |
| `uv run --env-file .env python -m app.core.query_log_report`    | Per-feature summary of the last 7 days        |
| `uv run python -m app.rag_evals.golden`                         | Checks the golden set against the test notes  |
| `uv run --env-file .env.eval python -m app.rag_evals.load_notes`     | Saves the test notes for the evals (once)     |
| `uv run --env-file .env.eval python -m app.rag_evals.harness --mode vector --k 5` | Scores one search mode           |
| `uv run --env-file .env.eval python -m app.rag_evals.compare --modes bm25 vector --save baselines` | Compares modes, saves the numbers |
| `uv run --env-file .env.eval python -m app.rag_evals.compare --modes bm25 vector --filters --save filters` | The same, with the golden date filters |
| `uv run --env-file .env.eval python -m app.rag_evals.threshold --mode vector` | Threshold sweep from 0.2 to 0.8 |
| `uv run --env-file .env.eval python -m app.rag_evals.compare --modes bm25 vector hybrid --save hybrid` | Hybrid against both baselines |
| `uv run --env-file .env.eval python -m app.rag_evals.compare --modes hybrid weighted-0.3 weighted-0.5 weighted-0.7 --save fusion` | RRF vs weighted fusion |
| `uv run --env-file .env.eval python -m app.rag_evals.compare --modes hybrid hybrid+rerank --save rerank` | With and without reranking |
| `uv run --env-file .env.eval python -m app.rag_evals.compare --modes hybrid hybrid+rewrite hybrid+multi-query hybrid+hyde --save rewriting` | The three rewriting techniques (add `--cases g031 ...` for a few questions) |
| `uv run --env-file .env.eval python -m app.rag_evals.judge --mode hybrid --limit 20 --hand-check 5` | Judges 20 answers, writes 5 for you to grade |
| `uv run python -m app.rag_evals.judge --agreement` | How often you and the judge agree |
| `uv run python -m app.ask_notes.evaluation.judge_check --agreement` | The judge against the owner's marks on 20 PDF answers |
| `uv run streamlit run app/rag_evals/ui.py` | The comparison UI on http://localhost:8501 |
| `uv run python -m app.rag_evals.chart --results final` | Draws the results chart from saved runs and prints its table |

## Docs

- [Results](results.md): every number, step by step.
- [Query log](query-log.md): what each row holds, what is never logged, and how the evals reuse it.
- [Deploy the live demo](deploy.md): why it's safe online, and the Streamlit Cloud steps.
