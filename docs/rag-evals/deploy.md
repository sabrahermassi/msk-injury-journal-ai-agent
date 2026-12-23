# Deploy the live demo

The comparison page (`app/rag_evals/ui.py`) goes online on Streamlit Community Cloud, which is free.

## Why it's safe to put online

- **The page only reads saved files.** It reads `eval/rag_evals/results/*.json`, `eval/rag_evals/golden.json` and `docs/rag-evals/results.png`.
- **What those files hold:** ids, numbers and the 80 golden questions about the 20 made-up test notes. No real notes, no answers, no database, no model.
- **It needs only three packages online:** streamlit, pandas and pydantic, listed in `app/rag_evals/requirements.txt`. It never imports the database or Ollama code.

## 1. Make the real results (on your machine)

```bash
uv run --env-file .env.eval python -m app.rag_evals.compare --modes bm25 vector hybrid weighted-0.7+minilm --save final
uv run --env-file .env.eval python -m app.rag_evals.judge --mode bm25 --judge-model qwen2.5:3b --limit 20   # and vector, hybrid, weighted-0.7+minilm
uv run python -m app.rag_evals.chart --results final                      # saves docs/rag-evals/results.png
uv run streamlit run app/rag_evals/ui.py                                  # check it looks right
```

Also keep the other saved runs (baselines, filters, hybrid, fusion, rerank, rewriting, rewriting-minilm), so visitors can compare any two. All of these were made and committed in steps 5 to 12, so for this project step 1 is already done.

## 2. Check, then commit the result files

Open one results file and one `judge-*.json` and check they hold only ids and numbers. Then:

```bash
git add eval/rag_evals/results/ docs/rag-evals/results.png
git commit -m "P3: real eval results and chart"
git push
```

Never `git add data/`: the hand-check file there holds answer text. `.gitignore` already blocks it.

## 3. Deploy

1. Go to https://share.streamlit.io and sign in with GitHub.
2. Create an app from your GitHub repo:
   - **Branch:** `main`
   - **Main file path:** `app/rag_evals/ui.py`
3. In the advanced settings, choose **Python 3.12**. Leave secrets empty: the page needs none.
4. Deploy. The first build takes a few minutes.
5. Copy the app link into the root `README.md` (the "Live demo" line).

**Which packages get installed:** Community Cloud looks for a requirements file next to the main file first, so it should install only the three packages. If the build log shows it installing everything (psycopg, ollama, fastapi), it used the root `uv.lock` instead. The page still works; the build is just slower.

## Updating it

Every push to `main` redeploys. New results: run the commands in step 1, commit the files, push.
