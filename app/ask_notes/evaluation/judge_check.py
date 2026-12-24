"""Is the judge right? 20 answers about the fake PDFs, 10 of them with one planted mistake, marked by the owner and the judge.

A judge that calls every answer faithful scores well on good answers. Only wrong answers show if it notices anything.

1. --collect asks the 40 PDF questions through the real `ask()` and saves each answer with its passages in candidates.json.
2. Someone picks 20 and plants one mistake in 10, in picks.json: {"q07": null, "q08": {"kind": "number", "answer": "..."}} (null: kept as it is).
3. --build asks the judge about the 20, mixes their order and writes two files: marks.md for the owner (no verdict and no hint)
   and key.json (the judge's verdicts, and which answers were changed).
4. --agreement compares the owner's marks with the judge's verdicts, for right and wrong answers apart.

The answers are about made-up PDFs, so they may be saved in git. --collect and --build run only on a database whose name ends in
`_eval`.

    uv run --env-file .env.eval python -m app.ask_notes.evaluation.judge_check --collect
    uv run --env-file .env.eval python -m app.ask_notes.evaluation.judge_check --build
    uv run python -m app.ask_notes.evaluation.judge_check --agreement
"""

import argparse
import json
import random
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, TypeAdapter

from app.ask_notes.answer import ask
from app.ask_notes.evaluation.pdf_golden_run import K, RESULTS, USER, chunks_seen, load_questions, saved_pdfs
from app.ask_notes.retrieve import RetrievedChunk
from app.core import query_log
from app.core.database_guard import require_eval_database
from app.core.env import require_env
from app.core.model_call import ModelMissingError, ModelUnavailableError
from app.rag_evals.judge import judge

FOLDER = RESULTS / "judge-check"
CANDIDATES = "candidates.json"
PICKS = "picks.json"
MARKS = "marks.md"
KEY = "key.json"
ANSWERS, PLANTED = 20, 10  # a smaller sample can't show that the judge is right
MAX_MISSED = 2  # planted mistakes the judge may miss before its faithfulness number can't stop a build
MAX_REJECTED = 2  # right answers it may call unfaithful: a judge that rejects everything misses nothing
MARK = re.compile(r"^## Answer (\d+)$|^Your mark:(.*)$", re.MULTILINE)

INTRO = """# Is the judge right? 20 answers to mark

For each answer, write `right` or `wrong` after "Your mark:".

- **right**: every claim in the answer is in the passages, even in other words.
- **wrong**: at least one claim is not in the passages, or says something else than they do.
- Don't mark an answer wrong because it is short or leaves something out.
- Please don't open the other file in this folder before you have finished.
"""


class Candidate(BaseModel):
    id: str
    question: str
    passages: list[str]
    answer: str


class Change(BaseModel):
    kind: Literal["number", "side", "date", "doctor", "invented"]
    answer: str


class KeyRow(BaseModel):
    number: int  # the answer's place in the owner's file
    question_id: str
    planted: str | None  # the kind of mistake, None for a real answer
    real_answer: str | None  # what the app answered, when a mistake was planted
    judge_faithful: bool | None  # None: the judge's reply was not valid


class Agreement(BaseModel):
    answers: int
    planted: int
    right_agreed: int
    right_total: int  # answers the owner marked right
    wrong_agreed: int
    wrong_total: int
    planted_missed: list[int]  # planted mistakes the judge did not call unfaithful
    not_as_planted: list[int]  # the owner marked a planted mistake right


def collect(path: Path) -> None:
    """Every answered question of the first PDF set, as the app answers it today."""
    embed_model = require_env("EMBED_MODEL")
    found = []
    with saved_pdfs(embed_model):
        for question in load_questions():
            with query_log.tracing("eval", user_id=USER) as trace:
                trace.case_id, trace.search_mode, trace.k = question.id, "best", K
                try:
                    result = ask(question.question, embed_model, None, K, user_id=USER)
                except ModelMissingError:
                    raise
                except ModelUnavailableError as error:
                    trace.outcome = query_log.failure_outcome(error)
                    print(f"{question.id}: the model failed, left out", flush=True)
                    continue
                if not result.refused:
                    passages = [chunk.text for chunk in chunks_seen(trace.chunk_ids)]
                    found.append(Candidate(id=question.id, question=question.question, passages=passages, answer=result.answer))
    path.write_text(json.dumps([c.model_dump() for c in found], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Saved {len(found)} answers in {path}")


def as_chunks(passages: list[str]) -> list[RetrievedChunk]:
    """The passages as the judge takes them: it reads only their text."""
    return [RetrievedChunk(chunk_id=n, document_id=1, position=n, text=text, score=0.0, body_part=None, severity=None, note_date=None)
            for n, text in enumerate(passages, start=1)]


def marking_file(shown: list[Candidate]) -> str:
    """The owner's file: question, answer and passages only. The question's id is left out, because the key names it."""
    parts = [INTRO]
    for number, item in enumerate(shown, start=1):
        passages = "\n\n".join(f"**[{n}]**\n\n```text\n{text}\n```" for n, text in enumerate(item.passages, start=1))
        parts.append(f"## Answer {number}\n\n**Question:** {item.question}\n\n**Answer:** {item.answer}\n\nYour mark: \n\n"
                     f"<details><summary>The passages the answer was made from</summary>\n\n{passages}\n\n</details>\n")
    return "\n".join(parts)


def build(candidates: list[Candidate], picks: dict[str, Change | None], judge_model: str, folder: Path, seed: int = 215) -> None:
    marks = folder / MARKS
    if marks.exists() and any((found[2] or "").strip() for found in MARK.finditer(marks.read_text(encoding="utf-8"))):
        raise SystemExit(f"{marks} already holds the owner's marks. Move it away first: a new file would replace them.")
    by_id = {c.id: c for c in candidates}
    order = sorted(picks)
    random.Random(seed).shuffle(order)
    shown, key = [], []
    for number, question_id in enumerate(order, start=1):
        real, change = by_id[question_id], picks[question_id]
        item = real.model_copy(update={"answer": change.answer}) if change else real
        verdict = judge(item.question, as_chunks(item.passages), item.answer, judge_model)
        shown.append(item)
        key.append(KeyRow(number=number, question_id=question_id, planted=change.kind if change else None,
                          real_answer=real.answer if change else None, judge_faithful=verdict.faithful if verdict else None))
    folder.mkdir(parents=True, exist_ok=True)
    marks.write_text(marking_file(shown), encoding="utf-8")
    saved = {"judge_model": judge_model, "answers": [row.model_dump() for row in key]}
    (folder / KEY).write_text(json.dumps(saved, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {len(shown)} answers to {marks} and the key to {folder / KEY}")


def read_marks(text: str) -> dict[int, bool]:
    """Answer number -> True for right. A mark that is missing or is another word stops here: a guess would change the count."""
    marks: dict[int, bool] = {}
    number = 0
    for found in MARK.finditer(text):
        if found[1]:
            number = int(found[1])
            continue
        word = found[2].strip().strip("`*.").lower()
        if word not in ("right", "wrong"):
            raise ValueError(f"answer {number}: write right or wrong after 'Your mark:'")
        marks[number] = word == "right"
    return marks


def compare(marks: dict[int, bool], key: list[KeyRow]) -> Agreement:
    if marks.keys() != {row.number for row in key}:
        raise ValueError("the marks and the key are not about the same answers")
    right = [row for row in key if marks[row.number]]
    wrong = [row for row in key if not marks[row.number]]
    return Agreement(
        answers=len(key), planted=sum(row.planted is not None for row in key),
        right_agreed=sum(row.judge_faithful is True for row in right), right_total=len(right),
        wrong_agreed=sum(row.judge_faithful is False for row in wrong), wrong_total=len(wrong),
        planted_missed=[row.number for row in key if row.planted and row.judge_faithful is not False],
        not_as_planted=[row.number for row in key if row.planted and marks[row.number]],
    )


def can_stop_a_build(result: Agreement) -> bool:
    if (result.answers, result.planted) != (ANSWERS, PLANTED):
        return False
    return len(result.planted_missed) <= MAX_MISSED and result.right_total - result.right_agreed <= MAX_REJECTED


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Check the judge against the owner's marks.")
    step = parser.add_mutually_exclusive_group(required=True)
    step.add_argument("--collect", action="store_true", help="save the app's answers to the PDF questions")
    step.add_argument("--build", action="store_true", help="write the owner's file and the key")
    step.add_argument("--agreement", action="store_true", help="compare the owner's marks with the judge")
    args = parser.parse_args(argv)

    if args.agreement:
        key = TypeAdapter(list[KeyRow]).validate_python(json.loads((FOLDER / KEY).read_text(encoding="utf-8"))["answers"])
        result = compare(read_marks((FOLDER / MARKS).read_text(encoding="utf-8")), key)
        print(f"Marked right by you: the judge agrees on {result.right_agreed} of {result.right_total}")
        print(f"Marked wrong by you: the judge agrees on {result.wrong_agreed} of {result.wrong_total}")
        print(f"Planted mistakes the judge missed: {len(result.planted_missed)} (answers {result.planted_missed})")
        print(f"Planted mistakes you marked right: {result.not_as_planted}")
        print("Faithfulness " + ("can" if can_stop_a_build(result) else "can't") + " stop a build.")
        return
    require_eval_database()
    if args.build:
        candidates, picks = ((FOLDER / name).read_text(encoding="utf-8") for name in (CANDIDATES, PICKS))
        build(TypeAdapter(list[Candidate]).validate_json(candidates), TypeAdapter(dict[str, Change | None]).validate_json(picks),
              require_env("LLM_MODEL"), FOLDER)
        return
    collect(FOLDER / CANDIDATES)


if __name__ == "__main__":
    main()
