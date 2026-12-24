---
name: run-app
description: Starts the whole app on the made-up notes, takes screenshots of its pages, then stops it. Use to show a visible change, or when asked to run, open or screenshot the app. Never opens the real journal.
---

# Run app

Starts the three parts of the app on the eval database, which holds only made-up notes, and takes screenshots.

## Never

- Start Python with `.env`: that is the real journal. Only `.env.eval`, and only with the command below, which checks the database first.
- Save a note, a PDF or a fact, correct a field, or press Save, Remember or Run query. It would change the results of the golden set. `screenshot.mjs` refuses those requests: don't get around it. To show a save, see "Show a save".
- Stop a program you did not start.

## 1. Check

- `.env.eval` must be there. List the folder's file names to see it, and never open it. If it is missing, stop and tell me to make it: the root `README.md`, "Eval database".
- Nothing may be listening on ports 8000, 3000 and 5173: `lsof -nP -iTCP:8000 -iTCP:3000 -iTCP:5173 -sTCP:LISTEN`. If something is, stop and tell me which port. It may be my own app on my real notes, and the page would show those.
- Postgres (port 5432) and Ollama (port 11434) must be running. If not, tell me.
- `api/node_modules` and `web/node_modules` must be there. If not, run `npm ci` in that folder.

## 2. Start

Three commands, each in the background, from the root of the repository. Keep their task ids for step 4.

```
uv run --env-file .env.eval python -c "from app.core.database_guard import require_eval_database as check; print('Database:', check(reader=True))" && uv run --env-file .env.eval fastapi dev app/api.py --no-reload
```

```
cd api && PORT=3000 PYTHON_URL=http://127.0.0.1:8000 npm run dev
```

```
cd web && npm run dev -- --strictPort
```

The first one must print a database name that ends in `_eval`. If it refuses, stop all three and tell me what it said.

Then wait until the app answers through all three parts, 2 minutes at most (Python loads the reranker first):

```
curl -sf --retry 60 --retry-delay 2 --retry-all-errors -o /dev/null http://localhost:5173/api/journal/body-parts && echo ready
```

If it does not become ready, read the output of the three tasks, stop them and tell me what failed.

## 3. Take screenshots

Save them in the scratchpad folder, never in the repository.

```
node .claude/skills/run-app/screenshot.mjs <page> <file.png>
```

- `<page>` is `today`, `ask`, `new`, `journal`, `documents` or `summary`. `docs/feature-map.md` says what is on each.
- `--ask "<question>"`: on the `ask` page, asks the question and waits for the answer. It adds one row to the question log (`query_log`), and nothing else.
- `--phone`: the size of a phone.
- `--steps <file.mjs>`: more steps before the screenshot, such as a filter or a click. The file is in the scratchpad folder and exports one function that gets the Playwright page: `export default async (page) => { ... }`.

Open each picture and check that it shows what you want to show. Then give me its full path and say in one line what to look at.

### Show a save

Answer the request in the browser with made-up data, so it never reaches the app. In the `--steps` file, before the click:

```
await page.route("**/api/notes", (route) => route.fulfill({ json: { ... } }));
```

Use `route.fulfill` only, never `route.continue`. The shape of the answer is in `docs/redesign/api-reference.md`. Say that the answer was made up when you show the picture.

## 4. Stop

Stop the three tasks you started, by their ids. Then run the `lsof` line of step 1 again: it must print nothing. If I ask you to leave the app open, say that it runs on the made-up notes, and that anything saved in it changes the results of the golden set.
