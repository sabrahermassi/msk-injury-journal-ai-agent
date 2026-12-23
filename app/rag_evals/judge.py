"""LLM as a judge: grade generated answers, not just retrieval.

For each golden question: search with one mode, let Project 2 write an answer from those chunks (with its
quote check), then ask the LLM two yes/no questions about the answer:
- faithful: is every claim in the answer supported by the passages? (no made-up facts)
- relevant: does the answer actually address the question?

Project 2's quote check proves the quotes are real. It can't prove the answer *agrees* with its quotes;
the judge checks that. Judges are imperfect, so a few verdicts are checked by hand (--hand-check).

Rates:
- faithfulness = faithful answers / answered questions (a refusal makes no claim, so it is left out)
- answer relevance = relevant answers / all questions (a refusal does not answer, so it counts as not relevant)

Needs Postgres with the test notes saved, and Ollama.
Run: uv run --env-file .env.eval python -m app.rag_evals.judge --mode hybrid --limit 20 --hand-check 5
     uv run python -m app.rag_evals.judge --agreement    (after filling in the hand-check file)
"""

import argparse
import json
import logging
import random
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError

from app.ask_notes.answer import AskResult, answer_from_chunks
from app.ask_notes.retrieve import RetrievedChunk
from app.ask_notes.setup_db import setup_db
from app.core import query_log
from app.core.database_guard import require_eval_database
from app.core.env import require_env
from app.core.llm import chat
from app.rag_evals.golden import GoldenCase, load_golden
from app.rag_evals.harness import new_run_id
from app.rag_evals.retriever import Retriever
from app.rag_evals.retrievers import EVAL_USER, MODES, make_retriever

logger = logging.getLogger(__name__)

RESULTS_DIR = Path("eval/rag_evals/results")
HAND_CHECK_PATH = Path("data/rag_evals/hand_check.jsonl")  # data/ is never committed: it holds answer text

SYSTEM = """You check an answer that an app gave about the user's own injury notes.
You get the question, the note passages the app could use, and the app's answer.
1. Split the answer into its claims: each separate fact it states.
2. For each claim, decide if the passages support it.
   Supported: the passages state it, even in other words, as a summary, or with "I"/"my" changed to "you"/"your".
   Not supported: it adds a fact that no passage states, or it contradicts a passage.
3. relevant: does the answer address the question that was asked?
Return JSON only: {"claims": [{"claim": "...", "supported": true}], "relevant": true}"""


class ClaimCheck(BaseModel):
    claim: str
    supported: bool


class JudgeReply(BaseModel):
    """What the judge model returns: one check per claim. Plain code turns it into the verdict."""

    claims: list[ClaimCheck] = Field(min_length=1)
    relevant: bool


class Verdict(BaseModel):
    faithful: bool
    relevant: bool


class JudgedCase(BaseModel):
    """One question's verdict. Ids and booleans only, so it can be saved next to the code."""

    case_id: str
    answered: bool
    faithful: bool | None  # None: refused (no claims to check) or the judge's reply was invalid
    relevant: bool | None


class JudgeSummary(BaseModel):
    mode: str
    judge_model: str
    run_id: str
    questions: int
    answered: int
    faithfulness: float  # faithful / answered and judged
    answer_relevance: float  # relevant / all questions (refusals count as not relevant)
    cases: list[JudgedCase]


def build_messages(question: str, chunks: list[RetrievedChunk], answer: str) -> list[dict[str, str]]:
    passages = "\n\n".join(f"[{number}] {chunk.text}" for number, chunk in enumerate(chunks, start=1))
    user = f"Question: {question}\n\nPassages:\n\n{passages}\n\nAnswer: {answer}"
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]


def judge(question: str, chunks: list[RetrievedChunk], answer: str, model: str | None = None) -> Verdict | None:
    """The judge's verdict, or None if its reply is not valid JSON in the right shape.

    The model checks claim by claim; plain code decides faithful = every claim supported. Asking a small
    model for one overall yes/no made it answer "not faithful" to every answer (step 10's first run).
    model: the judge model (default LLM_MODEL). A bigger model than the one that wrote the answer is better.
    """
    try:
        reply = JudgeReply.model_validate_json(chat(build_messages(question, chunks, answer), model=model))
    except ValidationError:
        logger.warning("judge reply was invalid")
        return None
    return Verdict(faithful=all(c.supported for c in reply.claims), relevant=reply.relevant)


def judge_case(
    case: GoldenCase, retriever: Retriever, run_id: str, k: int, judge_model: str | None = None
) -> tuple[JudgedCase, AskResult, list[RetrievedChunk], Verdict | None]:
    """Search, answer, judge one question. Logged as one eval row with the verdict."""
    with query_log.tracing("eval", user_id=EVAL_USER) as trace:
        trace.run_id, trace.case_id, trace.search_mode, trace.k = run_id, case.id, retriever.name, k
        with query_log.timed("retrieval_ms"):
            chunks = retriever.search(case.question, k)
        trace.chunk_ids, trace.scores = [c.chunk_id for c in chunks], [c.score for c in chunks]
        result = answer_from_chunks(case.question, chunks) if chunks else AskResult(answer="", citations=[], refused=True)
        verdict = None if result.refused else judge(case.question, chunks, result.answer, judge_model)
        faithful = verdict.faithful if verdict else None
        relevant = (verdict.relevant if verdict else None) if not result.refused else False
        trace.faithful, trace.answer_relevant = faithful, relevant
    judged = JudgedCase(case_id=case.id, answered=not result.refused, faithful=faithful, relevant=relevant)
    return judged, result, chunks, verdict


def summarize(mode: str, run_id: str, cases: list[JudgedCase], judge_model: str = "") -> JudgeSummary:
    answered = [c for c in cases if c.answered]
    judged_faithful = [c for c in answered if c.faithful is not None]
    return JudgeSummary(
        mode=mode, judge_model=judge_model, run_id=run_id, questions=len(cases), answered=len(answered),
        faithfulness=sum(bool(c.faithful) for c in judged_faithful) / len(judged_faithful) if judged_faithful else 0.0,
        answer_relevance=sum(bool(c.relevant) for c in cases) / len(cases) if cases else 0.0,
        cases=cases,
    )


def write_hand_check(rows: list[dict[str, object]], path: Path = HAND_CHECK_PATH) -> None:
    """The sample to grade by hand: question, passages, answer, the judge's verdict, and empty fields for yours."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as file:
        for row in rows:
            file.write(json.dumps({**row, "my_faithful": None, "my_relevant": None}, ensure_ascii=False) + "\n")


def agreement(path: Path = HAND_CHECK_PATH) -> tuple[int, int]:
    """(agreements, checks): one check per filled-in my_faithful and my_relevant."""
    agree = total = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        for mine, judges in (("my_faithful", "judge_faithful"), ("my_relevant", "judge_relevant")):
            if row.get(mine) is not None and row.get(judges) is not None:
                total += 1
                agree += row[mine] == row[judges]
    return agree, total


def main() -> None:
    parser = argparse.ArgumentParser(description="Judge generated answers for one search mode.")
    parser.add_argument("--mode", default="hybrid", choices=MODES)
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--judge-model", help="the model that judges (default: LLM_MODEL, the one that answers)")
    parser.add_argument("--limit", type=int, help="only the first N golden questions (the plan: 20)")
    parser.add_argument("--hand-check", type=int, default=0, metavar="N", help=f"write N random answers to {HAND_CHECK_PATH}")
    parser.add_argument("--agreement", action="store_true", help="compare your hand grades with the judge's")
    args = parser.parse_args()

    if args.agreement:
        agree, total = agreement()
        print(f"You and the judge agree on {agree} of {total} checks" + (f" ({agree / total:.0%})." if total else "."))
        return

    require_eval_database()  # --agreement, above, reads only the hand-check file
    setup_db()  # adds the judge's columns to a query_log created before this step
    retriever = make_retriever(args.mode, require_env("EMBED_MODEL"))
    judge_model = args.judge_model or require_env("LLM_MODEL")
    run_id = new_run_id(f"judge-{args.mode}")
    cases = load_golden()[: args.limit]
    judged, samples = [], []
    for case in cases:
        verdict_row, result, chunks, verdict = judge_case(case, retriever, run_id, args.k, judge_model)
        judged.append(verdict_row)
        if verdict is not None:
            samples.append({
                "case_id": case.id, "question": case.question, "passages": [c.text for c in chunks],
                "answer": result.answer, "judge_faithful": verdict.faithful, "judge_relevant": verdict.relevant,
            })

    summary = summarize(args.mode, run_id, judged, judge_model)
    print(f"Run {run_id}: {summary.answered}/{summary.questions} answered, judged by {judge_model}")
    print(f"Faithfulness: {summary.faithfulness:.0%} of answers   Answer relevance: {summary.answer_relevance:.0%} of questions")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / f"judge-{args.mode}-{judge_model.replace(':', '-')}.json"
    path.write_text(summary.model_dump_json(indent=2) + "\n", encoding="utf-8")
    print(f"Saved {path}")
    if args.hand_check:
        write_hand_check(random.sample(samples, min(args.hand_check, len(samples))))
        print(f"Grade {HAND_CHECK_PATH} by hand (set my_faithful and my_relevant to true or false), then run --agreement")


if __name__ == "__main__":
    main()
