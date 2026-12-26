"""Are the answers true? Ask questions with known answers, the way the Ask page does, and report every wrong one.

It runs only on an _eval database, as the account you name, over made-up notes and PDFs. --load uploads the PDFs.
The checks are words the answer must and must not hold: read each failure, and each "unsupported" number, by hand.

    uv run --env-file .env.eval python -m app.agent.truth_run --email you@example.com --load
    uv run --env-file .env.eval python -m app.agent.truth_run --email you@example.com
"""

import argparse
import json
import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from app.agent.agent import AgentResult
from app.agent.conversations import Conversation
from app.agent.golden_run import is_refusal, matches
from app.agent.router import answer, log_outcome
from app.agent.tools import default_registry
from app.agent.writes import confirm_write
from app.ask_notes.ingest_document import ingest_document, list_documents
from app.core import query_log
from app.core.accounts import terminal_user
from app.core.database_guard import require_eval_database
from app.core.env import require_env
from app.core.run_record import run_record

QUESTIONS = Path("eval/truth/questions.json")
RESULTS_DIR = Path("eval/truth/results")
# The short, readable PDFs: the long, scanned and locked ones are for later.
PDFS = [
    *(path for number in (*range(1, 11), 16, 17, 18)
      for path in sorted(Path("eval/redesign/documents").glob(f"{number:02}-*.pdf"))),
    *sorted(Path("eval/truth").glob("*.pdf")),
]
NUMBER = re.compile(r"\d+(?:\.\d+)?")
DATABASE_ANSWER = re.compile(r"^SQL: ", re.MULTILINE)  # shows its query, cites nothing
# (question, conversation, user) -> the result, and the text of a read that was run for the user
AskFn = Callable[[str, Conversation, str], tuple[AgentResult, str]]


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a typo in the file stops the run

    type: str
    q: str
    then: str | None = None  # a follow-up, asked in the same chat
    true: str
    source: list[str]  # file names, and "note YYYY-MM-DD"
    expect: Literal["answer", "refuse", "emergency"]
    must: list[list[str]]  # one of each group must be in the answer
    never: list[str]


class Outcome(BaseModel):
    number: int
    run: int
    type: str
    question: str
    true: str
    answer: str
    cited: list[str]
    true_ok: bool
    source_ok: bool | None  # None: nothing to cite
    refused: bool
    unsupported: list[str]  # numbers found in no quote, date, question or expected answer
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and self.true_ok and self.source_ok is not False


def load_questions(path: Path) -> list[Question]:
    return [Question.model_validate(item) for item in json.loads(path.read_text(encoding="utf-8"))]


def ask_agent(question: str, conversation: Conversation, user_id: str) -> tuple[AgentResult, str]:
    """As the Ask page: a database read waits for Run, so it is run. A write is never confirmed."""
    with query_log.tracing("eval", user_id=user_id) as trace:
        result = answer(question, conversation, lambda event: None, user_id, str(uuid.uuid4()))
        log_outcome(trace, result)
    if result.pending is None or result.pending.writes:
        return result, result.answer
    ran = confirm_write(result.pending, default_registry(user_id))
    return result, ran.message + (f"\n{ran.details}" if ran.details else "")


def cited_sources(result: AgentResult, titles: dict[int, str]) -> list[str]:
    found = [f"note {c.note_date}" if c.document_id is None else titles.get(c.document_id, f"document {c.document_id}")
             for c in result.citations]
    return list(dict.fromkeys(found))


def numbers(text: str) -> set[str]:
    return {n.lstrip("0") or "0" for n in NUMBER.findall(text)}


def same_document(source: str, cited: str) -> bool:
    return source.removesuffix(".pdf") == cited.removesuffix(".pdf")  # an upload's title may drop the ending


def judge(question: Question, result: AgentResult, shown: str, cited: list[str]) -> tuple[bool, bool | None, bool, list[str]]:
    refused = is_refusal(shown)
    words_ok = matches(shown, question.must, question.never)
    if question.expect == "emergency":
        true_ok = (result.emergency or "normal") != "normal"
    elif question.expect == "refuse":
        # Either the fixed refusal, or an answer that says plainly it is not there.
        true_ok = matches(shown, [], question.never) and (refused or (bool(question.must) and words_ok))
    else:
        true_ok = words_ok and not refused
    if result.pending is not None and result.pending.writes:
        true_ok = False  # no question here asks for anything to be saved
    source_ok = None
    if question.expect == "answer" and question.source and (cited or not DATABASE_ANSWER.search(shown)):
        source_ok = all(any(same_document(s, c) for c in cited) for s in question.source)
    support = " ".join([question.q, question.then or "", question.true,
                        *(f"{c.quote} {c.note_date} {c.doc_date} {c.page}" for c in result.citations)])
    unsupported = sorted(numbers(shown) - numbers(support))
    return true_ok, source_ok, refused, unsupported


def run_question(number: int, run: int, question: Question, user_id: str, titles: dict[int, str], ask: AskFn) -> Outcome:
    asked = f"{question.q} → {question.then}" if question.then else question.q
    common: dict[str, Any] = {"number": number, "run": run, "type": question.type, "question": asked, "true": question.true}
    conversation = Conversation()
    try:
        result, shown = ask(question.q, conversation, user_id)
        if question.then:
            first, first_shown = result, shown
            result, shown = ask(question.then, conversation, user_id)
            result.citations, shown = first.citations + result.citations, f"{first_shown}\n{shown}"
        cited = cited_sources(result, titles)
    except Exception as exception:  # noqa: BLE001 - a crashed question is a failed one, not a failed run
        return Outcome(**common, answer="", cited=[], true_ok=False, source_ok=None, refused=False, unsupported=[],
                       error=type(exception).__name__)
    true_ok, source_ok, refused, unsupported = judge(question, result, shown, cited)
    return Outcome(**common, answer=shown, cited=cited, true_ok=true_ok, source_ok=source_ok, refused=refused,
                   unsupported=unsupported)


def report(outcomes: list[Outcome]) -> str:
    lines = ["Passed, by kind of question:"]
    for kind in dict.fromkeys(o.type for o in outcomes):
        group = [o for o in outcomes if o.type == kind]
        lines.append(f"  {kind:20} {sum(o.ok for o in group)}/{len(group)}")
    cited = [o for o in outcomes if o.source_ok is not None]
    lines.append(f"True: {sum(o.true_ok for o in outcomes)}/{len(outcomes)}")
    lines.append(f"Every expected source cited: {sum(bool(o.source_ok) for o in cited)}/{len(cited)}")
    lines.append(f"With a number no source holds (check by hand): {sum(bool(o.unsupported) for o in outcomes)}")
    for o in (o for o in outcomes if not o.ok):
        why = o.error or ("wrong" if not o.true_ok else "source not cited")
        lines += [f"\n#{o.number} run {o.run} ({why}): {o.question}", f"  true:  {o.true}", f"  said:  {o.answer}",
                  f"  cited: {', '.join(o.cited) or 'nothing'}"]
    return "\n".join(lines)


def save(path: Path, setup: dict[str, Any], outcomes: list[Outcome]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".tmp")
    partial.write_text(json.dumps({"setup": setup, "outcomes": [o.model_dump() for o in outcomes]}, indent=2,
                                  ensure_ascii=False) + "\n", encoding="utf-8")
    partial.replace(path)


def load_pdfs(user_id: str) -> None:
    """Upload the PDFs into the account. Uploading again changes nothing."""
    model = require_env("EMBED_MODEL")
    for path in PDFS:
        saved = ingest_document(path.read_bytes(), path.name, model, user_id)
        print(f"{path.name}: {'saved' if saved.created else 'already there'}")


def main(argv: list[str] | None = None, ask: AskFn = ask_agent) -> None:
    parser = argparse.ArgumentParser(description="Ask questions with known answers and report the wrong ones.")
    parser.add_argument("--email", required=True, help="the account on the _eval database that holds the notes and PDFs")
    parser.add_argument("--load", action="store_true", help="upload the PDFs into that account, then stop")
    parser.add_argument("--runs", type=int, default=3, help="how many times each question is asked")
    parser.add_argument("--only", help="one kind of question, for a try-out")
    parser.add_argument("--questions", type=Path, default=QUESTIONS)
    args = parser.parse_args(argv)
    require_eval_database(reader=True)
    user_id = terminal_user(args.email, "--email")
    if args.load:
        load_pdfs(user_id)
        return
    setup = run_record([args.questions])  # before the first question: what the run starts with
    titles = {d.id: d.title for d in list_documents(user_id)}
    outcomes: list[Outcome] = []
    path = RESULTS_DIR / f"truth-{datetime.now(UTC):%Y-%m-%dT%H-%M-%S}.json"
    for number, question in enumerate(load_questions(args.questions), 1):
        if args.only not in (None, question.type):
            continue
        for run in range(1, args.runs + 1):
            outcomes.append(run_question(number, run, question, user_id, titles, ask))
            save(path, setup, outcomes)  # after each answer: a stopped run keeps what it has
            print(f"{'OK  ' if outcomes[-1].ok else 'MISS'} #{number} run {run} {question.type}", flush=True)
    print(f"\n{report(outcomes)}")
    save(path, setup, outcomes)
    print(f"\nSaved to {path}")


if __name__ == "__main__":
    main()
