# Decision: how the agent answers from the journal

Project 4.1, step 1, "Choose and justify". Based on the numbers in [benchmark.md](benchmark.md)
(66 questions, 80 synthetic notes, qwen2.5:3b). Status: **chosen**. The system design and the agent are built on it.

## The choice

**Keep RAG, with Project 3's search, behind the agent's askNotes tool.** BM25 and vector search fused
0.3 / 0.7, MiniLM reranks 20 chunks down to 5, no 0.65 cutoff. Already connected
([best_search.py](../../app/ask_notes/best_search.py)).

Since the Medical PDFs step, the answer drops chunks MiniLM scores under -10.0, unless a named doctor or date narrowed
the search ([measured](pdf-ingestion-spec.md#rerank-cutoff-measured)).

Nothing else changes: no new columns, no summary table, pgvector stays.

## Why

| | rag-best (chosen) | Best alternative |
| --- | --- | --- |
| Right answers | 47 of 66 (71%) | combo 49 (74%), cag 46 (70%) |
| Time per question | 1.7 s | combo 3.3 s, cag 1.4 s |
| Model calls | 1 | combo 2 |
| Tokens sent | ~390, the same at any journal size | cag ~5,870, growing with every note |

- **Best single option, at the lowest cost that holds up over time.** cag scores the same but sends
  15 times the tokens, and its prompt grows: at about 311 tokens a month (projected from note dates) it fills the 32,768-token context
  in about 7 to 8 years.
- **The search was the problem, not RAG.** Today's plain vector search with the 0.65 cutoff got 41 right;
  the same model and prompt with Project 3's search got 47.
- **Already built and tested.** Project 3 measured it; Project 4.1 connected it.

## Rejected, and why

| Option | Result | Why not |
| --- | --- | --- |
| Combination (agent picks rag-best or cag) | 49 (74%) | +2 questions is within noise, for twice the time and a second call; its router prompt was written after seeing the results |
| CAG (every note in the prompt) | 46 (70%) | Level with rag-best at 15 times the tokens, and it stops fitting in about 7 to 8 years |
| Summary per injury in the prompt | 42 (64%) | Worse than plain notes and 3 times slower; even with correct counts in the summary, the model got 4 of 10 count questions |
| SQL written by the model | 17 (26%) | The 3B model searches whole phrases and counts notes, not injuries |
| Better extraction (fields on save) | sql 17 → 18, summary 42 → 41 with perfect fields | Perfect fields barely change the answers |
| A bigger model (7B) | cag about 46 after checking by hand | No better than 3B with a better search |

## Known limit

**Counts and averages.** "How many times did I hurt my back?" and "What was my average pain?" are wrong
with every option: count at most 5 of 10 on 3B, aggregate at most 1 of 3. The model can't count reliably,
and counting notes isn't counting injuries. Not solved by this choice; written down so it isn't hidden.

## What this changes in the Project 4.1 plan

The plan expected structured fields on save, SQL for exact questions and one summary per injury. The
numbers don't support them, so those phases are not needed. The system design (Project 4.1, step 4)
will describe the system as chosen here.
