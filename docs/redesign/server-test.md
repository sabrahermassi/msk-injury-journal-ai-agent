# Server test: can a free server run the app?

Project 4.2 hosts the app on one free server, with the models on that server. This says which free servers exist,
and how to test one with made-up notes only. **The owner runs it. Claude never gets the server's keys.**

## Free servers

Read on the providers' own pages on 2026-12-24. The app needs room for a 3B model, an 8B guard model, the search
model and Postgres: about 12 GB at least.

| Provider | Free offer | Enough? |
| --- | --- | --- |
| [Oracle Cloud Always Free](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm) | Arm: "2 OCPUs and 12 GB of memory", 200 GB disk, 10 TB a month out, "for the life of the account", in the home region | The only candidate. Tight |
| [Google Cloud](https://docs.cloud.google.com/free/docs/free-cloud-features) | One `e2-micro`, US regions, 1 GB a month out. The page shows no RAM; needs a billing account | No: a micro machine |
| [AWS](https://aws.amazon.com/free/) | Credits, up to $200; the account closes after 6 months or when they run out | No: not lasting |
| [Azure](https://azure.microsoft.com/en-us/pricing/free-services) | Free amounts for 12 months; no free server size on the pages read | No: not shown, not lasting |
| [Render](https://render.com/docs/free) | 0.1 CPU, 512 MB, sleeps after 15 idle minutes, no lasting disk | No |
| [Hugging Face Spaces](https://huggingface.co/docs/hub/spaces-overview) | 2 CPU, 16 GB, disk not lasting; a Docker Space needs a paid plan | No |

**Recommendation: Oracle Cloud, Arm (A1), all 2 OCPUs and 12 GB in one server, Ubuntu 24.04.**

What to know first:

- **It may be too slow.** Two Arm cores run the model on the CPU. Only this test can say.
- **It may be too small** once staging, production, the worker and the guard model all run.
- **Creating it may fail** with "out of host capacity". Oracle calls that temporary: try again later.
- **The region is for good:** Always Free servers must be in the account's home region. Pick one in your country or near it.
- **Idle servers may be taken back:** when CPU, network and memory all stay under 20% for 7 days. Models kept loaded hold memory over 20%, but the app lets them go after 1 idle hour today. The design keeps them loaded.
- **Not checked:** whether signing up needs a card, and what can be charged. Oracle's sign-up pages refused to load here. Read them before you sign up; a free account must stay free.

## Set up the server

1. Create the server (Ubuntu 24.04, Arm, 2 OCPUs, 12 GB). Open only SSH. Log in with a key.
2. Run this on the server, then log out and in again:

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y git tmux
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker "$USER"
curl -fsSL https://ollama.com/install.sh | sh
curl -LsSf https://astral.sh/uv/install.sh | sh
```

3. Get the code and the models (several GB):

```bash
git clone https://github.com/sabrahermassi/msk-injury-journal-ai-agent.git
cd msk-injury-journal-ai-agent
ollama pull qwen2.5:3b
ollama pull nomic-embed-text
ollama pull llama-guard3:8b
uv sync
```

Before the pull request that adds this test is merged, also run `git switch task/217-system-design`.

4. Start an empty database for made-up data. The password is only for this test: Postgres listens inside the server only.
Use a test server with its own Postgres: this setup sets the password of `injury_reader`, which would break another database that uses that login.

```bash
docker compose up -d --wait
docker compose exec db createdb -U injury injury_eval
printf '%s\n' \
  'OLLAMA_URL=http://localhost:11434' \
  'LLM_MODEL=qwen2.5:3b' \
  'EMBED_MODEL=nomic-embed-text' \
  'GUARD_MODEL=llama-guard3:8b' \
  'AGENT_ROUTER=hybrid' \
  'DATABASE_URL=postgresql://injury:injury@localhost:5432/injury_eval' \
  'READER_DATABASE_URL=postgresql://injury_reader:server-test@localhost:5432/injury_eval' \
  > .env.eval
```

5. Run the test, inside `tmux` so a dropped connection does not stop it:

```bash
tmux new -s test
uv run --env-file .env.eval python -m app.agent.server_check
```

Run one test at a time: two on the same database delete each other's PDFs.

## What the test does

- Saves the made-up notes, then reads every fake PDF and times each one. Three are refused on purpose.
- Asks 100 simple questions, one at a time, through the same code the web page uses.
- Samples the machine's memory once a second, lists the loaded models, and times database connections.
- **Passes when at least 95 of the 100 finish within 15 seconds.** An error, a run out of time or an answer that failed its checks does not count, however fast. Neither does a database question the app refused to run.
- **Also fails** when a good PDF could not be read, or when the crisis guard gave no answer even once. The test waits for it as long as the app does, 5 s; it does not time the call itself. Without these, a server too slow for them could pass.
- Deletes the PDFs, and writes `eval/redesign/results/server-check-<time>.json`: ids and numbers only.

The last lines look like this (the numbers are yours):

```text
PASS: 97 of 100 simple questions within 15 s (95 needed), guard failed 0 times, PDFs as expected. Saved to eval/redesign/results/server-check-....json.
```

## The same test on the owner's Mac

One run on 2026-12-24, M4 with 24 GB, `AGENT_ROUTER=hybrid`, to compare a server with
(`eval/redesign/results/server-check-2026-12-24T19-04-31.json`):

| What | Result |
| --- | --- |
| Questions within 15 s | **97 of 100**: pass. Two gave no answer that passed its checks, and one database question was refused |
| All answers | p50 2.8 s, p95 7.8 s, slowest 14.3 s |
| 19 questions about notes | p95 6.2 s |
| 81 questions about PDFs | p95 7.9 s |
| PDF reading | 15 read, 3 refused, slowest 7.1 s, at most 4.7 s a page |
| Models in memory | 8.0 GB: guard 5.0, answers 2.6, search vectors 0.3 |
| Database | 4 connections a question. 11 at once: p95 114 ms, no error |
| Crisis guard | 0 failures recorded |

- **A server may be about 1.6 times slower than the Mac and still pass**: 95 answers would then still take under 15 s. This run gives 1.9 and an earlier one 1.6, so plan with the lower one.
- The Mac runs the models on its graphics chip. The free server has only two processor cores, so **expect it to fail on speed** (a guess, not measured).
- The models alone take two thirds of the free server's 12 GB.

## Send back

Paste the last printed block and the results file into `/work-next resume 217`. No address, user name or key.

Also check by hand:

- **Memory:** `peak_used_mb` should leave about 2 GB free of 12,288 (an estimate), for the second copy (staging), the worker, the TS API and the proxy, which this test does not run.
- **PDFs:** `slowest_pdf_s`, and `seconds_per_page_max` times 50 pages.

## If it fails

- **Too slow:** decide the hosting again. The choices: a smaller guard model, a paid server, or hosting only the demo.
- **Too little memory:** decide whether staging runs only during a deploy, or the guard model changes. Turning the guard off is not proposed: the phrase lists alone catch 16 of 23 crisis messages.
