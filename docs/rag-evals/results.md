# Results

Every number on the 80 golden questions, k = 5. Each step adds its row. "Run on your machine" means the number needs Ollama (`nomic-embed-text`, `qwen2.5:3b`): fill it in from the command shown.

## Baselines (step 4)

```bash
uv run --env-file .env.eval python -m app.rag_evals.compare --modes bm25 vector --save baselines
```

| Mode   | Hit@5   | Recall@5 | MRR      | Avg ms | Keyword | Paraphrase | Multi | Filtered |
| ------ | ------- | -------- | -------- | ------ | ------- | ---------- | ----- | -------- |
| BM25   | 78%     | 77%      | 0.64     | 16     | 93%     | 71%        | 75%   | 25%      |
| Vector | **90%** | **89%**  | **0.76** | 47     | 87%     | **90%**    | 100%  | 100%     |

- **BM25 numbers are real**: BM25 needs no model, only the text and the chunker, so they are the same on your machine (milliseconds will differ).
- Filtered questions are vague on purpose ("How bad was the knee pinch?"); without their date filter, BM25 finds the right note only 1 time in 4. Step 5 adds the filters.
- BM25 missed 18: g011, g019, g031, g032, g037, g038, g041, g048, g051, g052, g053, g059, g063, g064, g074, g078, g079, g080. Most are paraphrases ("sewn up" vs "stitches", "crash my bicycle" vs "fall on my bike").

## Filters and thresholds (step 5)

```bash
uv run --env-file .env.eval python -m app.rag_evals.compare --modes bm25 vector --filters --save filters
uv run --env-file .env.eval python -m app.rag_evals.threshold --mode vector
```

| Mode           | Hit@5   | Recall@5 | MRR      | Filtered questions |
| -------------- | ------- | -------- | -------- | ------------------ |
| BM25           | 78%     | 77%      | 0.64     | 25% (1/4)          |
| BM25 + filters | 79%     | 78%      | 0.65     | 50% (2/4)          |
| Vector           | 90%     | 89%      | 0.76     | 100% (4/4)         |
| Vector + filters | 89%     | 88%      | 0.75     | 75% (3/4)          |

- The filter only touches the 4 filtered questions, so the overall numbers barely move. With correct dates (the run I was given), BM25 + filters finds 3/4.
- These BM25 numbers assume each note's date was extracted correctly. On your machine the dates come from `qwen2.5:3b`; if it got one wrong, your filtered number can be lower.
- **On my machine, filters hurt vector (4/4 → 3/4) and helped BM25 less (1/4 → 2/4).** Cause: `qwen2.5:3b` got 3 of the 20 note dates wrong. June 12 (n12) and July 8 (n14) were saved with no date, and June 1 (n11) was saved as May 30, a date mentioned inside the note. A note with no date never matches a date filter, so g080 ("What happened to my shoulder?", June 1-15) cannot find n12.
- **Lesson:** a filter can only remove notes, so a wrong date makes the right note invisible, which is worse than no filter. Filters are only as reliable as the extracted metadata. Possible fix: read the date from the note's first line with code instead of the LLM.

Threshold sweep (vector, my run):

| Min score | Recall@5 | Unanswerable kept |
| --------- | -------- | ----------------- |
| 0.20      | 89%      | 8/8               |
| 0.30      | 89%      | 8/8               |
| 0.40      | 89%      | 8/8               |
| 0.50      | 89%      | 8/8               |
| 0.60      | 87%      | 6/8               |
| 0.65      | 81%      | 2/8               |
| 0.70      | 58%      | 0/8               |
| 0.80      | 10%      | 0/8               |

Chosen threshold: **0.65** (keep Project 2's value), because it is the knee of the curve:

- From 0.20 to 0.50 nothing changes: every unanswerable question still gets chunks (8/8), so the cutoff filters nothing.
- At 0.65, 6 of the 8 unanswerable questions get no chunk (2/8 kept) for a cost of 8 points of recall (89% → 81%).
- At 0.70 all 8 are dropped, but recall falls to 58%: too many right answers are thrown away.
- 0.60 loses only 2 points of recall but still lets 6 of the 8 unanswerable questions through, so it refuses far less.

## Hybrid with RRF (step 6)

```bash
uv run --env-file .env.eval python -m app.rag_evals.compare --modes bm25 vector hybrid --save hybrid
```

| Mode   | Hit@5 | Recall@5 | MRR  | Avg ms | Keyword | Paraphrase | Multi | Filtered |
| ------ | ----- | -------- | ---- | ------ | ------- | ---------- | ----- | -------- |
| BM25   | 78%   | 77%      | 0.64 | 16     | 93%     | 71%        | 75%   | 25%      |
| Vector | 90%   | 89%      | **0.76** | 46 | 87%     | 90%        | 100%  | 100%     |
| Hybrid | **91%** | **90%** | 0.73 | 62    | 93%     | 90%        | 100%  | 75%      |

Hybrid beats BM25 on hit@5 and MRR: yes. Beats vector: no (hit@5 +1 point, MRR 0.73 vs 0.76). **Keep hybrid: no. Vector stays the default.**

- Hybrid gets BM25's keyword strength (93% vs vector's 87%) and keeps vector's paraphrase score (90%), so it finds one more question in total.
- But it ranks the right chunk lower on average (MRR 0.73 vs 0.76): BM25's top picks push vector's good first places down to 2nd or 3rd.
- +1 point of hit@5 is 1 question out of 80: noise, not proof. Hybrid is also the slowest (62 ms: it runs both searches).
- No filters in this run, so the filtered column is rough: hybrid finds 3/4 vague questions, vector 4/4.

## Weighted fusion vs RRF (step 7)

```bash
uv run --env-file .env.eval python -m app.rag_evals.compare --modes hybrid weighted-0.3 weighted-0.5 weighted-0.7 --save fusion
```

| Mode                 | Hit@5 | Recall@5 | MRR  | Keyword | Paraphrase | Multi | Filtered | Avg ms |
| -------------------- | ----- | -------- | ---- | ------- | ---------- | ----- | -------- | ------ |
| Vector (step 4)      | 90%   | 89%      | 0.76 | 87%     | 90%        | 100%  | 100%     | 46     |
| Hybrid (RRF)         | 91%   | 90%      | 0.73 | 93%     | 90%        | 100%  | 75%      | 69     |
| Weighted, 0.3 vector | 90%   | 89%      | 0.72 | 97%     | 86%        | 100%  | 75%      | 61     |
| Weighted, 0.5 vector | 91%   | 91%      | 0.75 | 93%     | 90%        | 100%  | 75%      | 62     |
| Weighted, 0.7 vector | 94%   | 93%      | 0.80 | 90%     | 95%        | 100%  | 100%     | 64     |

**Chosen fusion method:** weighted, 0.7 vector, because it is the only mode that beats vector on both hit@5 and MRR by more than the noise.

- Hit@5 94% against vector's 90%: 75 of 80 questions against 72, so 3 more questions found. RRF found only 1 more (73).
- Why not RRF under the "1 or 2 questions" rule in `weighted-fusion.md`: weighted-0.7 beats RRF by only 2 questions, but RRF already failed step 6 (MRR 0.73, below vector). So the fallback is vector alone, and weighted-0.7 beats vector by 3 questions and 0.04 MRR.
- MRR 0.80 against vector's 0.76 and RRF's 0.73: the right passage also ranks higher. RRF lowered MRR because it gives BM25 an equal vote.
- It wins on paraphrase (95% against 90%) and keeps all 4 filtered questions (RRF lost 1). Keyword drops from RRF's 93% to 90%, still above vector's 87%.
- Cost: about 18 ms more than vector alone (64 against 46), from running BM25 too. No model call is added.
- The trend rises with the vector weight (0.3, then 0.5, then 0.7). This is how much to trust each search, not a rule: BM25 is a helper, vector leads.
- Caveat: 0.7 was picked on the same 80 questions it was scored on, so the real gain may be a little smaller. 3 questions is a small margin; re-check it when the golden set grows.

## Reranking (step 8)

```bash
uv run --env-file .env.eval python -m app.rag_evals.compare --modes hybrid hybrid+rerank weighted-0.7 weighted-0.7+rerank weighted-0.7+minilm weighted-0.7+bge --save rerank
```

| Mode                      | Hit@5 | Recall@5 | MRR  | Avg ms | Keyword | Paraphrase | Multi | Filtered |
| ------------------------- | ----- | -------- | ---- | ------ | ------- | ---------- | ----- | -------- |
| Hybrid (RRF)              | 91%   | 90%      | 0.73 | 71     | 93%     | 90%        | 100%  | 75%      |
| Hybrid + LLM rerank       | 92%   | 92%      | 0.68 | 8096   | 97%     | 93%        | 50%   | 100%     |
| Weighted 0.7 (step 7)     | 94%   | 93%      | 0.80 | 66     | 90%     | 95%        | 100%  | 100%     |
| Weighted 0.7 + LLM rerank | 94%   | 92%      | 0.69 | 7871   | 93%     | 93%        | 100%  | 100%     |
| Weighted 0.7 + MiniLM     | 99%   | 98%      | 0.81 | 749    | 100%    | 98%        | 100%  | 100%     |
| Weighted 0.7 + bge        | 94%   | 92%      | 0.75 | 785    | 100%    | 88%        | 100%  | 100%     |

Worth the delay: **yes, for the MiniLM cross-encoder only**, because it is the only reranker that beats weighted 0.7 on hit@5 by more than 1 or 2 questions without lowering MRR.

- **MiniLM**: 79 of 80 questions found, against 75 without reranking: 4 more, and only 1 miss left. MRR 0.81 against 0.80, so the right passage is not pushed down. Cost: about 0.7 s more per question (749 ms against 66). The first question also loads the model, so part of that average is a one-time load.
- **LLM reranker (qwen2.5:3b)**: no gain in hit@5 (94%, same as without), and MRR drops from 0.80 to 0.69: it moves wrong passages above right ones. About 8 s per question. Dropped. A 3B chat model scoring 20 passages in one JSON reply is the wrong tool; this is why cross-encoders are the standard.
- **bge**: no gain in hit@5 (94%) and MRR drops to 0.75, mainly on paraphrase questions (88% against 95%). Bigger is not better on these notes. Dropped.
- **Hybrid rows**: kept for the later steps that use hybrid; reranking on top of RRF has the same problem (MRR 0.73 to 0.68).
- **Caveat**: MiniLM was picked from 3 rerankers on the same 80 questions it was scored on, so the real gain may be a little smaller. 4 questions is a clearer margin than step 7's 3.
- **In the app since Project 4.1**: this step was the eval only. Project 4.1 made weighted 0.7 + MiniLM the search behind the agent's askNotes tool ([best_search.py](../../app/ask_notes/best_search.py)), with no 0.65 cutoff, because MiniLM scores are on a different scale ([benchmark](../redesign/benchmark.md)).

## Query rewriting (step 9)

```bash
uv run --env-file .env.eval python -m app.rag_evals.compare --modes hybrid hybrid+rewrite hybrid+multi-query hybrid+hyde --cases <10 worst ids>
uv run --env-file .env.eval python -m app.rag_evals.compare --modes hybrid hybrid+rewrite hybrid+multi-query hybrid+hyde --save rewriting
```

| Mode                 | 10 worst: hit@5 | All 80: hit@5 | All 80: MRR | Avg ms |
| -------------------- | --------------- | ------------- | ----------- | ------ |
| Hybrid               |                 |               |             |        |
| Hybrid + rewrite     |                 |               |             |        |
| Hybrid + multi-query |                 |               |             |        |
| Hybrid + HyDE        |                 |               |             |        |

Kept: ____ (or none), because ____.

On the chosen pipeline (weighted 0.7 + MiniLM):

```bash
uv run --env-file .env.eval python -m app.rag_evals.compare --modes weighted-0.7+minilm weighted-0.7+rewrite+minilm weighted-0.7+multi-query+minilm weighted-0.7+hyde+minilm --save rewriting-minilm
```

| Mode                  | Hit@5 | Recall@5 | MRR  | Avg ms | Keyword | Paraphrase | Multi | Filtered |
| --------------------- | ----- | -------- | ---- | ------ | ------- | ---------- | ----- | -------- |
| Weighted 0.7 + MiniLM | 99%   | 98%      | 0.81 | 209    | 100%    | 98%        | 100%  | 100%     |
| + rewrite             | 98%   | 97%      | 0.81 | 406    | 97%     | 98%        | 100%  | 100%     |
| + multi-query         | 99%   | 98%      | 0.81 | 1026   | 100%    | 98%        | 100%  | 100%     |
| + HyDE                | 96%   | 96%      | 0.80 | 1044   | 97%     | 95%        | 100%  | 100%     |

Kept on the chosen pipeline: **none**, because no technique found more questions, and each one adds an LLM call before every search.

- **Rewrite**: 78 of 80 against 79, about 0.2 s slower. It lost a keyword question (keyword 97% against 100%): the rewritten query dropped an exact word the note used.
- **Multi-query**: same 79 of 80 and the same MRR, about 0.8 s slower. Four searches found nothing the first one missed.
- **HyDE**: 77 of 80, the worst, about 0.8 s slower. The made-up note pulls the search toward invented details, and it lost keyword and paraphrase questions.
- Why nothing helped here: the pipeline already found 79 of 80, so there was almost nothing left to fix, and the notes are short diary entries in the same words the questions use. These techniques matter more on long documents, where questions and text differ more; test them again there.
- MiniLM's time (209 ms here, 749 ms in step 8) is lower because the model was already downloaded and cached; step 8's average included the first download and load.

## Faithfulness judge (step 10)

```bash
uv run --env-file .env.eval python -m app.rag_evals.judge --mode weighted-0.7+minilm --limit 20 --hand-check 5
uv run python -m app.rag_evals.judge --agreement
```

Run on the chosen pipeline (weighted 0.7 + MiniLM), first 20 golden questions, judged by **qwen2.5:3b** (the same model that answers).

| Judge                                  | Answered | Faithfulness | Answer relevance | Agreement with hand check |
| -------------------------------------- | -------- | ------------ | ---------------- | ------------------------- |
| First version (one verdict per answer) | 16/20    | 0%           | 80%              | 5 of 10 (50%)             |
| Claim by claim                         | 16/20    | 100%         | 80%              | 10 of 10 (100%)           |

- Answered 16 of 20: 3 answers failed the quote check twice and were refused, 1 question came back "not found". Refusals count as not relevant, so relevance is 16/20 = 80%.
- First version: the judge called every answer "not faithful", even though all 5 hand-checked answers were correct. Agreement was 5 of 10: it matched on relevance and missed on faithfulness every time. The 0% was the judge failing, not the answers.
- Fix: the judge lists each claim in the answer and marks it supported or not; code (not the model) decides faithful = every claim supported. Rewording and "my" to "your" count as supported. After the fix the judge agreed with the hand check on 10 of 10.
- Limits: the hand check is 5 answers, and all 5 were good, so it shows the judge accepts correct answers but not yet that it rejects wrong ones. A stronger check would add answers with a deliberate wrong fact, and grade 30 or more.
- Two answers (g013, g014) say "I" instead of "you". The facts are right, so they are faithful; the wording is a prompt issue for the answer step, not the judge.

## Comparison UI (step 11)

```bash
uv run streamlit run app/rag_evals/ui.py
```

A = `rerank: weighted-0.7`, B = `rerank: weighted-0.7+minilm` (both from the step 8 run).

From A to B: **4 fixed · 0 broke** · 7 ranked higher · 12 ranked lower · 57 same.

- The 4 fixed questions are the jump from 94% to 99% hit@5 (75 to 79 of 80). MiniLM broke none.
- 12 questions ranked lower but stayed in the top 5, so hit@5 did not drop; the 7 that ranked higher and the 4 fixed outweigh them, and MRR still went up (0.80 to 0.81).

## Results chart (step 12)

```bash
uv run --env-file .env.eval python -m app.rag_evals.compare --modes bm25 vector hybrid weighted-0.7+minilm --save final
uv run --env-file .env.eval python -m app.rag_evals.judge --mode bm25 --judge-model qwen2.5:3b --limit 20
uv run --env-file .env.eval python -m app.rag_evals.judge --mode vector --judge-model qwen2.5:3b --limit 20
uv run --env-file .env.eval python -m app.rag_evals.judge --mode hybrid --judge-model qwen2.5:3b --limit 20
uv run python -m app.rag_evals.chart --results final
```

![Results chart](results.png)

Hit rate@5 and MRR: all 80 golden questions, one run of the four modes together (`final.json`). Faithfulness and answer relevance: the first 20 questions, judged by qwen2.5:3b.

| Mode                  | Hit rate@5 | MRR  | Faithfulness | Answer relevance | Answered |
| --------------------- | ---------- | ---- | ------------ | ---------------- | -------- |
| BM25                  | 0.78       | 0.64 | 0.94         | 0.85             | 17/20    |
| Vector                | 0.90       | 0.76 | 0.83         | 0.75             | 18/20    |
| Hybrid (RRF)          | 0.91       | 0.73 | 0.94         | 0.85             | 17/20    |
| Weighted 0.7 + MiniLM | 0.99       | 0.81 | 1.00         | 0.80             | 16/20    |

Hybrid (RRF) beats both baselines: **on hit rate yes, on MRR no** (0.73 against vector's 0.76). That is why step 7 tried weighted fusion.

Final choice: **weighted 0.7 + MiniLM**, because it beats both baselines and hybrid on both retrieval scores (99% hit rate against 90% for vector, MRR 0.81 against 0.76), its answers are the most faithful, and it costs about 0.2 s per question once MiniLM is loaded (177 ms average here).

- **Better search did not clearly give better answers.** Faithfulness counts only answered questions: 16 of 17 for BM25 and hybrid, 15 of 18 for vector, 16 of 16 for the final pipeline. Relevance counts all 20 questions (each one is 5%): 17, 15, 17 and 16 of 20. The gaps are 1 to 3 answers, which is within noise for 20 questions. Relevance is even one answer lower for the final pipeline (80% against 85%).
- **The answer step is the limit now, not search.** In every mode, the 3B model refuses 2 to 4 of 20 questions, either after failing its quote check twice or by replying "not found". Those refusals count as not relevant. A better answer model or prompt would move these scores more than more search work.
- The first 20 golden questions are all keyword questions, where BM25 is already strong (93%), so the judged sample favours BM25. Paraphrase questions, where vector and MiniLM help most, were not judged.
