"""Project 4.1: answer the same golden questions six ways and compare them.

- rag: the 5 closest chunks above the 0.65 cutoff (plain vector search), then one answer call
- rag-best: Project 3's chosen search (weighted 0.7 + MiniLM), top 5, no cutoff, then one answer call
- cag: every note in the prompt, oldest first, then one answer call (context-augmented generation)
- sql: one call writes a SELECT on the journal, code runs it, one call answers from the rows
- combo: one call picks rag-best or cag for the question (like the agent picking a tool), then that answers
- summary: like cag, plus a per-injury summary (counts, dates, pain levels) worked out in code from the saved fields

The answer prompt is the same for all six: only what goes in the context changes.
Runs on the synthetic notes (load them first with app.redesign.synthetic). Fake data, so it prints answers.
Needs Postgres and Ollama.

Run: uv run --env-file .env.eval python -m app.redesign.compare
Quick try: add --limit 3 --only cag
Another model: add --model qwen2.5:7b (pull it first with: ollama pull qwen2.5:7b)
SQL on perfect fields: add --only sql --user synthetic-truth (save them first with app.redesign.synthetic --truth)
Project 3's search: add --only rag-best (the first question downloads MiniLM once if it isn't cached)
Combination: add --only combo
Summary: add --only summary (and --user synthetic-truth for the summary from perfect fields)
"""

import argparse
import json
import re
import time
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Protocol

from ollama import Client  # noqa: TID251 - it sets its own context size
from psycopg import sql as psql
from pydantic import BaseModel, Field

from app.agent.database import QUOTED, UnsafeQueryError, clean, nulls_last
from app.ask_notes.answer import MIN_SCORE
from app.ask_notes.retrieve import RetrievedChunk, retrieve
from app.core.database_guard import require_eval_database
from app.core.db import connect
from app.core.env import require_env
from app.rag_evals.retrievers import make_retriever
from app.redesign.measure_data import estimate_tokens
from app.redesign.synthetic import SYNTHETIC_USER, TRUTH_USER

GOLDEN_PATH = Path("eval/redesign/golden.json")
RESULTS_DIR = Path("eval/redesign/results")
TIMEOUT_SECONDS = 120.0  # the slowest real call (CAG on 7B, first question) took 32 s; a stuck call counts as wrong
MAX_REPLY_TOKENS = 512  # stops a runaway reply; a right answer or query is far shorter
MODEL_CONTEXT = 32_768
ROW_LIMIT = 50
MAX_CELL_CHARS = 200
TOP_K = 5
STRATEGIES = ("rag", "rag-best", "cag", "sql", "summary", "combo")
BEST_SEARCH = "weighted-0.7+minilm"  # Project 3's chosen search: BM25 + vector fused 0.3/0.7, MiniLM reranks 20 to 5
NEW_INJURY_DAYS = 30  # notes about one body part more than 30 days apart are two injuries

ANSWER = """You answer questions about the user's own injury journal.
Use ONLY the {source} below. If they do not contain the answer, say you could not find it. Never guess.
Answer in one or two sentences, with the dates and numbers the {source} give."""

# No example values: with "like 'right knee'" in the schema, the model put right knee into unrelated queries.
SCHEMA = (
    "journal(id integer, note_date date, body_part text, injury text, cause text, "
    "severity integer from 1 to 10, text text)"
)

WRITE_SQL = f"""Write one PostgreSQL SELECT that answers the user's question from this view:
{SCHEMA}
- body_part and injury are lowercase; a body part can have a side. Match them with ILIKE and the words from the question.
- To find words in a note, use text ILIKE '%word%'.
- Some notes have no severity, body part or date.
Return only the SQL, nothing else."""


class GoldenCase(BaseModel):
    id: str
    kind: str
    question: str
    answer: str  # the right answer, for people reading the results
    expect: list[list[str]] = Field(min_length=1)  # every group must match; any word in a group counts
    forbid: list[str] = []  # any of these makes the answer wrong ("three times ... and once" is not 3)


def load_golden(path: Path = GOLDEN_PATH) -> list[GoldenCase]:
    return [GoldenCase.model_validate(item) for item in json.loads(path.read_text(encoding="utf-8"))]


ORDINAL = re.compile(r"(?<=\d)(?:st|nd|rd|th)\b")


def matches(answer: str, expect: list[list[str]], forbid: list[str] | None = None) -> bool:
    """True when every group has at least one of its words in the answer, and no forbidden word is in it."""
    text = ORDINAL.sub("", answer.lower())  # "September 19th" counts as "September 19"; 119 still isn't 19
    if any(re.search(word_pattern(word), text) for word in forbid or []):
        return False
    return all(any(re.search(word_pattern(word), text) for word in group) for group in expect)


def word_pattern(word: str) -> str:
    """'3' must not match inside '13'; a word like '-04-' that starts or ends with a symbol needs no edge."""
    word = word.lower()
    start = r"(?<!\w)" if word[0].isalnum() else ""
    end = r"(?!\w)" if word[-1].isalnum() else ""
    return start + re.escape(word) + end


@dataclass
class Outcome:
    answer: str = ""
    calls: int = 0
    context_tokens: int = 0  # estimated size of everything sent to the model, summed over the calls
    error: str | None = None
    sql: list[str] = field(default_factory=list)
    route: str | None = None  # combo only: which way the router picked


Call = Callable[[list[dict[str, str]]], str]


def context_size(tokens: int) -> int:
    """num_ctx for a prompt: room for the answer, rounded up to 2,048, at least Ollama's 4,096."""
    needed = tokens + 1_024
    return min(MODEL_CONTEXT, max(4_096, -(-needed // 2_048) * 2_048))


def ollama_call(messages: list[dict[str, str]], model: str | None = None) -> str:
    """One plain-text answer. num_ctx is set from the prompt size, so a long prompt is not cut.
    num_predict caps the reply, so a model that keeps writing can't hang the run.
    model=None uses LLM_MODEL from .env."""
    tokens = estimate_tokens(sum(len(m["content"]) for m in messages))
    client = Client(host=require_env("OLLAMA_URL"), timeout=TIMEOUT_SECONDS)
    response = client.chat(
        model=model or require_env("LLM_MODEL"),
        messages=messages,
        options={"temperature": 0, "num_ctx": context_size(tokens), "num_predict": MAX_REPLY_TOKENS},
    )
    return response.message.content or ""


def sent_tokens(messages: list[dict[str, str]]) -> int:
    return estimate_tokens(sum(len(m["content"]) for m in messages))


def answer_with(source: str, context: str, question: str, call: Call, outcome: Outcome) -> Outcome:
    messages = [
        {"role": "system", "content": ANSWER.format(source=source) + "\n\n" + context},
        {"role": "user", "content": question},
    ]
    outcome.answer = call(messages)
    outcome.calls += 1
    outcome.context_tokens += sent_tokens(messages)
    return outcome


# ---------- the three ways ----------

def all_notes(user_id: str = SYNTHETIC_USER) -> list[str]:
    with connect(with_vectors=False) as conn:
        rows = conn.execute("SELECT text FROM notes WHERE user_id = %s ORDER BY id", (user_id,)).fetchall()
    return [row[0] for row in rows]


def cag_context(notes: list[str]) -> str:
    return "\n\n".join(f"Note {i}:\n{text}" for i, text in enumerate(notes, start=1))


def run_cag(question: str, notes: list[str], call: Call, outcome: Outcome | None = None) -> Outcome:
    return answer_with("notes", cag_context(notes), question, call, outcome or Outcome())


# ---------- summary + notes: CAG with per-injury facts computed from the saved fields ----------

@dataclass
class Injury:
    body_part: str
    pains: list[tuple[date, int | None]]  # in date order


def injuries(rows: list[tuple[date | None, str | None, int | None]]) -> list[Injury]:
    """Group notes into injuries: same body part, at most NEW_INJURY_DAYS between notes.
    Notes without a date or a body part are left out."""
    found: list[Injury] = []
    last: dict[str, Injury] = {}
    dated = [(when, part, pain) for when, part, pain in rows if when is not None and part]
    for when, part, pain in sorted(dated, key=lambda r: (r[1], r[0])):
        current = last.get(part)
        if current and (when - current.pains[-1][0]).days <= NEW_INJURY_DAYS:
            current.pains.append((when, pain))
        else:
            last[part] = Injury(part, [(when, pain)])
            found.append(last[part])
    return sorted(found, key=lambda i: i.pains[0][0])


def average(values: list[int]) -> str:
    return f"{sum(values) / len(values):.2f}".rstrip("0").rstrip(".")


def build_summary(rows: list[tuple[date | None, str | None, int | None]]) -> str:
    """Counts, dates and pain levels worked out in code, so the model doesn't have to count or add up."""
    header = (f"Injuries (computed from the saved fields; notes about one body part more than "
              f"{NEW_INJURY_DAYS} days apart count as two injuries):")
    lines = [header]
    for number, injury in enumerate(injuries(rows), start=1):
        pains = [p for _, p in injury.pains if p is not None]
        levels = ", ".join(f"{d}: {'no level' if p is None else p}" for d, p in injury.pains)
        worst = f"worst {max(pains)}, average {average(pains)}" if pains else "no pain level"
        lines.append(f"{number}. {injury.body_part}, {injury.pains[0][0]} to {injury.pains[-1][0]}, "
                     f"{len(injury.pains)} note{'s' if len(injury.pains) > 1 else ''}, {worst}. Pain by date: {levels}")
    dated = [r for r in rows if r[0]]
    per_year = Counter(str(r[0].year) for r in dated if r[0])
    per_month = Counter(f"{r[0]:%Y-%m}" for r in dated if r[0])
    lines.append("Notes per year: " + ", ".join(f"{y}: {n}" for y, n in sorted(per_year.items())))
    lines.append("Notes per month: " + ", ".join(f"{m}: {n}" for m, n in sorted(per_month.items())))
    for year in sorted(per_year):
        pains = [r[2] for r in dated if r[0] and str(r[0].year) == year and r[2] is not None]
        if pains:
            lines.append(f"Average pain in {year}, over the {len(pains)} notes that give one: {average(pains)}")
    if len(dated) < len(rows):
        lines.append(f"Notes without a date: {len(rows) - len(dated)}")
    return "\n".join(lines)


def summary_rows(user_id: str = SYNTHETIC_USER) -> list[tuple[date | None, str | None, int | None]]:
    with connect(with_vectors=False) as conn:
        rows = conn.execute("SELECT note_date, body_part, severity FROM notes WHERE user_id = %s", (user_id,)).fetchall()
    return [(r[0], r[1], r[2]) for r in rows]


def run_summary(question: str, notes: list[str], summary: str, call: Call, outcome: Outcome | None = None) -> Outcome:
    context = f"Summary:\n{summary}\n\nNotes:\n{cag_context(notes)}"
    return answer_with("summary and notes", context, question, call, outcome or Outcome())


def run_rag(question: str, call: Call, user_id: str = SYNTHETIC_USER, outcome: Outcome | None = None) -> Outcome:
    outcome = outcome or Outcome()
    chunks = [c for c in retrieve(question, require_env("EMBED_MODEL"), None, TOP_K, user_id=user_id) if c.score >= MIN_SCORE]
    if not chunks:
        outcome.answer = "I could not find that in your notes."  # no model call, like the app
        return outcome
    context = "\n\n".join(f"Passage {i}:\n{c.text}" for i, c in enumerate(chunks, start=1))
    return answer_with("passages", context, question, call, outcome)


class Search(Protocol):
    def search(self, question: str, top_k: int) -> list[RetrievedChunk]: ...


def run_rag_best(question: str, call: Call, search: Search, outcome: Outcome | None = None) -> Outcome:
    """Project 3's search. No 0.65 cutoff: the reranker's scores aren't cosine similarities."""
    outcome = outcome or Outcome()
    chunks = search.search(question, TOP_K)
    if not chunks:
        outcome.answer = "I could not find that in your notes."
        return outcome
    context = "\n\n".join(f"Passage {i}:\n{c.text}" for i, c in enumerate(chunks, start=1))
    return answer_with("passages", context, question, call, outcome)


# Written from the first results (rag-best won count, trend and none; cag won advice and value),
# so the combination's score is optimistic: the router was tuned on the same questions.
ROUTE = """Pick how to answer a question about the user's injury journal. Reply with one word only.
search: finds the 5 passages closest to the question. Use it for when something happened, how many times,
how something changed over time, or whether something happened at all.
read_all: reads every note. Use it for what someone said or advised, what helped, or a detail such as a time,
a distance or a pain level."""


def pick_route(reply: str) -> str:
    """'read_all' (or 'read all') means cag; anything else, including an odd reply, means rag-best."""
    return "cag" if re.search(r"read[_ ]all", reply, re.IGNORECASE) else "rag-best"


def run_combo(question: str, call: Call, search: Search, notes: list[str], outcome: Outcome | None = None) -> Outcome:
    outcome = outcome or Outcome()
    messages = [{"role": "system", "content": ROUTE}, {"role": "user", "content": question}]
    reply = call(messages)
    outcome.calls += 1  # counted now, so a failure in the answer step keeps it
    outcome.context_tokens += sent_tokens(messages)
    outcome.route = pick_route(reply)
    if outcome.route == "cag":
        return run_cag(question, notes, call, outcome)
    return run_rag_best(question, call, search, outcome)


def strip_fences(text: str) -> str:
    """Models often wrap SQL in ```sql ... ```: keep what is inside."""
    fenced = re.search(r"```(?:sql)?\s*(.+?)```", text, re.DOTALL | re.IGNORECASE)
    return (fenced.group(1) if fenced else text).strip()


# The model's SQL is untrusted: it could name the real notes in ways no word list catches
# (U&"not\0065s" is notes). So it runs as a role that can read nothing but a temporary copy of the
# chosen user's rows. The role is created once; it can't log in and has no other grants.
EVAL_ROLE = "redesign_eval"
MAKE_EVAL_ROLE = """DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'redesign_eval') THEN
        CREATE ROLE redesign_eval NOLOGIN;
    END IF;
    IF NOT pg_has_role(current_user, 'redesign_eval', 'MEMBER') THEN
        EXECUTE format('GRANT redesign_eval TO %I', current_user);
    END IF;
END $$"""
COPY_JOURNAL = (
    "CREATE TEMP TABLE journal ON COMMIT DROP AS SELECT id, note_date, body_part, injury, cause, severity, text"
    " FROM notes WHERE user_id = %s"
)


def run_select(model_sql: str, user_id: str = SYNTHETIC_USER) -> tuple[list[str], list[tuple[object, ...]]]:
    """Run the model's SELECT on a copy of this user's notes only, as a role that can read nothing else.

    In one transaction that is always rolled back: copy the user's rows into a temporary journal table,
    let the eval role read it, switch to that role, run the query with a time limit. A query that names
    any real table fails with "permission denied". only_journal() is a first, friendlier check.
    """
    model_sql = nulls_last(only_journal(clean(model_sql)))
    query = psql.SQL("SELECT * FROM ({model}) AS q LIMIT {limit}").format(model=psql.SQL(model_sql), limit=ROW_LIMIT)
    with connect(with_vectors=False, read_limits=True, admin=True) as conn:  # making a role is an admin job
        conn.execute(MAKE_EVAL_ROLE)
        conn.commit()
        with conn.transaction(force_rollback=True):
            conn.execute(COPY_JOURNAL, (user_id,))
            conn.execute(psql.SQL("GRANT SELECT ON journal TO {}").format(psql.Identifier(EVAL_ROLE)))
            conn.execute(psql.SQL("SET LOCAL ROLE {}").format(psql.Identifier(EVAL_ROLE)))
            cursor = conn.execute(query)
            columns = [c.name for c in cursor.description or []]
            return columns, cursor.fetchall()


def rows_text(columns: list[str], rows: list[tuple[object, ...]]) -> str:
    lines = [" | ".join(columns)]
    lines += [" | ".join(str(v)[:MAX_CELL_CHARS] for v in row) for row in rows]
    return "\n".join(lines) if rows else "(no rows)"


OTHER_TABLES = re.compile(r"\b(notes|chunks|query_log|memory_facts|write_requests|public|pg_\w+|information_schema)\b", re.IGNORECASE)


def only_journal(model_sql: str) -> str:
    """Refuse a query that names any table but journal (outside quoted text). A first, readable check: the
    real guard is the eval role in run_select, because a name can be spelled in ways this misses."""
    if OTHER_TABLES.search(QUOTED.sub("''", model_sql)):
        raise UnsafeQueryError("only the journal view can be read")
    return model_sql


Select = Callable[[str], tuple[list[str], list[tuple[object, ...]]]]


def run_sql(question: str, call: Call, select: Select = run_select, outcome: Outcome | None = None) -> Outcome:
    outcome = outcome or Outcome()
    messages = [{"role": "system", "content": WRITE_SQL}, {"role": "user", "content": question}]
    for _ in (1, 2):  # one retry with the error, like the agent
        reply = call(messages)
        outcome.calls += 1
        outcome.context_tokens += sent_tokens(messages)
        query = strip_fences(reply)
        outcome.sql.append(query)
        try:
            columns, rows = select(query)
        except Exception as error:  # noqa: BLE001  a refused or failed query goes back to the model once
            outcome.error = type(error).__name__
            messages += [{"role": "assistant", "content": reply},
                         {"role": "user", "content": f"That query failed ({type(error).__name__}). Write a corrected one."}]
            continue
        outcome.error = None
        context = f"The SQL was:\n{query}\n\nThe result:\n{rows_text(columns, rows)}"
        return answer_with("query result", context, question, call, outcome)
    outcome.answer = "The query failed twice."
    return outcome


# ---------- running and reporting ----------

@dataclass
class CaseResult:
    case_id: str
    kind: str
    strategy: str
    correct: bool
    seconds: float
    calls: int
    context_tokens: int
    answer: str
    error: str | None
    sql: list[str]
    route: str | None = None


Run = Callable[[str, Outcome], Outcome]  # question, and the outcome to fill in as each step finishes


def run_case(case: GoldenCase, strategy: str, run: Run) -> CaseResult:
    start = time.perf_counter()
    outcome = Outcome()
    try:
        outcome = run(case.question, outcome)
    except Exception as error:  # noqa: BLE001  a crash counts as a wrong answer, and the run goes on
        outcome.error = type(error).__name__  # calls, tokens and SQL from the steps that finished stay
    seconds = time.perf_counter() - start
    return CaseResult(case.id, case.kind, strategy, matches(outcome.answer, case.expect, case.forbid) and not outcome.error,
                      round(seconds, 2), outcome.calls, outcome.context_tokens, outcome.answer, outcome.error,
                      outcome.sql, outcome.route)


def report(results: list[CaseResult]) -> list[str]:
    lines = []
    kinds = sorted({r.kind for r in results})
    for strategy in STRATEGIES:
        mine = [r for r in results if r.strategy == strategy]
        if not mine:
            continue
        n = len(mine)
        right = sum(r.correct for r in mine)
        by_kind = ", ".join(
            f"{k} {sum(r.correct for r in mine if r.kind == k)}/{sum(r.kind == k for r in mine)}"
            for k in kinds if any(r.kind == k for r in mine)
        )
        lines.append(
            f"{strategy}: {right} of {n} right ({round(100 * right / n)}%), "
            f"{sum(r.seconds for r in mine) / n:.1f} s, {sum(r.calls for r in mine) / n:.1f} calls, "
            f"about {round(sum(r.context_tokens for r in mine) / n):,} tokens sent per question"
        )
        lines.append(f"  by kind: {by_kind}")
        routes = sorted({r.route for r in mine if r.route})
        if routes:
            lines.append("  routes: " + ", ".join(f"{route} {sum(r.route == route for r in mine)}" for route in routes))
    return lines


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare RAG, Project 3 search, CAG, SQL and summary on the golden questions.")
    parser.add_argument("--only", default=",".join(STRATEGIES), help="comma-separated: rag,rag-best,cag,sql,summary,combo")
    parser.add_argument("--limit", type=int, default=0, help="only the first N questions")
    parser.add_argument("--model", default=None, help="the answering model; default: LLM_MODEL from .env")
    parser.add_argument("--user", default=SYNTHETIC_USER, choices=[SYNTHETIC_USER, TRUTH_USER],
                        help="whose notes: synthetic (extracted fields) or synthetic-truth (true fields)")
    args = parser.parse_args()
    require_eval_database()

    strategies = [s for s in args.only.split(",") if s in STRATEGIES]
    cases = load_golden()[: args.limit or None]
    notes = all_notes(args.user)
    if not notes:
        raise SystemExit(f"No notes for {args.user}: run app.redesign.synthetic first (with --truth for {TRUTH_USER}).")
    model = args.model or require_env("LLM_MODEL")
    best = make_retriever(BEST_SEARCH, require_env("EMBED_MODEL"), args.user) if {"rag-best", "combo"} & set(strategies) else None
    summary = build_summary(summary_rows(args.user)) if "summary" in strategies else ""

    def call(messages: list[dict[str, str]]) -> str:
        return ollama_call(messages, model)

    print(f"{len(cases)} questions on {len(notes)} notes of {args.user} "
          f"(about {estimate_tokens(len(cag_context(notes))):,} tokens), model {model}")
    def rag_best(question: str, outcome: Outcome) -> Outcome:
        assert best is not None  # made above whenever rag-best runs
        return run_rag_best(question, call, best, outcome)

    def combo(question: str, outcome: Outcome) -> Outcome:
        assert best is not None
        return run_combo(question, call, best, notes, outcome)

    runs: dict[str, Run] = {
        "rag": lambda q, o: run_rag(q, call, args.user, o),
        "rag-best": rag_best,
        "combo": combo,
        "cag": lambda q, o: run_cag(q, notes, call, o),
        "sql": lambda q, o: run_sql(q, call, lambda query: run_select(query, args.user), o),
        "summary": lambda q, o: run_summary(q, notes, summary, call, o),
    }
    results = []
    for strategy in strategies:
        for case in cases:
            result = run_case(case, strategy, runs[strategy])
            results.append(result)
            print(f"{strategy} {case.id} {'right' if result.correct else 'WRONG'}{f' via {result.route}' if result.route else ''} {result.seconds:.1f}s: {result.answer[:150]!r}")
    print("\n" + "\n".join(report(results)))
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    safe_model = re.sub(r"[^\w.-]", "-", model)
    stamp = f"{datetime.now().astimezone():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"  # two runs in one second can't collide
    path = RESULTS_DIR / f"compare-{args.user}-{len(notes)}-notes-{safe_model}-{stamp}.json"
    path.write_text(json.dumps([asdict(r) for r in results], indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"Saved {path}")


if __name__ == "__main__":
    main()
