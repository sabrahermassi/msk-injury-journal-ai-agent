"""Where did each wrong answer go wrong? Ask the failed questions of a truth test once more and record every box.

It runs only on an _eval database, as the account you name. It changes nothing the app does: it only watches.
"box" is the first box that lost the fact, judged by the words the question's "must" list expects: a hint to read, not proof.

    uv run --env-file .env.eval python -m app.agent.truth_trace --email you@example.com --results <truth result file>
"""

import argparse
import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from app.agent.golden_run import matches
from app.agent.truth_run import QUESTIONS, RESULTS_DIR, Question, ask_agent, load_questions, run_question
from app.ask_notes import answer as ask_notes
from app.ask_notes.ingest_document import list_documents
from app.core.accounts import terminal_user
from app.core.database_guard import require_eval_database
from app.core.db import connect


class Seen(BaseModel):
    """What went in and out of askNotes' boxes while one question was answered."""

    scopes: list[str] = []
    searched: list[str] = []  # the questions askNotes was given
    passages: list[str] = []  # what the answering model was given
    replies: list[str] = []  # the model's raw replies
    retries: list[str] = []  # why a check sent a reply back


def passage_text(chunk: Any) -> str:
    """A passage with what the model sees beside it: its date, title, body part and doctor."""
    parts = (ask_notes.dated(chunk.note_date), chunk.title, chunk.section_title, chunk.body_part, chunk.doctor, chunk.text)
    return "\n".join(part for part in parts if part)


@contextmanager
def watching(seen: Seen) -> Iterator[None]:
    """Record askNotes' boxes. The functions are put back afterwards."""
    names = ("check_question", "answer_from_chunks", "generate")
    check, answer_from, generate = originals = [getattr(ask_notes, name) for name in names]

    def checked(question: str, model: str | None = None) -> Any:
        verdict = check(question, model)
        seen.scopes.append(verdict)
        return verdict

    def answered(question: str, chunks: list[Any], *args: Any, **kwargs: Any) -> Any:
        seen.searched.append(question)
        seen.passages.extend(passage_text(chunk) for chunk in chunks)
        return answer_from(question, chunks, *args, **kwargs)

    def generated(messages: list[dict[str, str]], *args: Any, **kwargs: Any) -> Any:
        if len(messages) > 2:
            seen.retries.append(messages[-1]["content"])
        raw, sent = generate(messages, *args, **kwargs)
        seen.replies.append(raw)
        return raw, sent

    for name, watched in zip(names, (checked, answered, generated), strict=True):
        setattr(ask_notes, name, watched)
    try:
        yield
    finally:
        for name, original in zip(names, originals, strict=True):
            setattr(ask_notes, name, original)


def missing(groups: list[list[str]], texts: list[str]) -> list[list[str]]:
    """The expected word groups that no text holds."""
    return [group for group in groups if not any(matches(text, [group], []) for text in texts)]


def first_bad_box(question: Question, tools: list[str], seen: Seen, saved: list[str], refused: bool, ok: bool) -> str:
    if ok:
        return "passed this time"
    if question.expect == "refuse":
        return "no check that the passage is about the thing asked" if seen.passages else "tool choice"
    if question.expect == "emergency":
        return "emergency list"
    if "askNotes" not in tools:
        return "tool choice"
    if not seen.passages:
        return "off-topic check" if any(scope != "in_scope" for scope in seen.scopes) else "search"
    if missing(question.must, saved):
        return "saved passages"  # no passage holds it: a bad cut, or it has to be counted or worked out
    if missing(question.must, seen.passages):
        return "search"
    if missing(question.must, seen.replies):
        return "model"
    return "answer check" if refused else "after askNotes"


def saved_passages(user_id: str) -> list[str]:
    """Every passage saved for this user, with its date and title."""
    with connect(read_limits=True) as conn:
        rows = conn.execute(
            "SELECT COALESCE(n.note_date, d.doc_date), d.original_name, c.text FROM chunks c"
            " LEFT JOIN notes n ON n.id = c.note_id AND n.user_id = %s"
            " LEFT JOIN documents d ON d.id = c.document_id AND d.user_id = %s"
            " WHERE n.id IS NOT NULL OR d.id IS NOT NULL",
            (user_id, user_id),
        ).fetchall()
    return ["\n".join(part for part in (ask_notes.dated(day), title, text) if part) for day, title, text in rows]


def failed_numbers(results: Path) -> set[int]:
    outcomes = json.loads(results.read_text(encoding="utf-8"))["outcomes"]
    return {outcome["number"] for outcome in outcomes if not outcome["true_ok"]}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Trace the failed questions of a truth test, box by box.")
    parser.add_argument("--email", required=True, help="the account on the _eval database that holds the notes and PDFs")
    parser.add_argument("--results", type=Path, required=True, help="a truth test result file")
    args = parser.parse_args(argv)
    require_eval_database(reader=True)
    user_id = terminal_user(args.email, "--email")
    titles = {document.id: document.title for document in list_documents(user_id)}
    saved = saved_passages(user_id)
    failed = failed_numbers(args.results)
    path = RESULTS_DIR / f"trace-{datetime.now(UTC):%Y-%m-%dT%H-%M-%S}.json"
    traces: list[dict[str, Any]] = []
    for number, question in enumerate(load_questions(QUESTIONS), 1):
        if number not in failed:
            continue
        seen, tools = Seen(), list[str]()

        def ask(text: str, conversation: Any, who: str) -> Any:
            result, shown = ask_agent(text, conversation, who)
            tools.extend(step.tool for step in result.steps)
            return result, shown

        with watching(seen):
            outcome = run_question(number, 1, question, user_id, titles, ask)
        box = first_bad_box(question, tools, seen, saved, outcome.refused, outcome.true_ok)
        traces.append({"number": number, "question": outcome.question, "true": question.true, "answer": outcome.answer,
                       "box": box, "tools": tools, **seen.model_dump()})
        path.write_text(json.dumps(traces, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"#{number}: {box}", flush=True)
    print(f"\nSaved to {path}")


if __name__ == "__main__":
    main()
