"""The Medical PDFs golden run: score the questions of eval/redesign/documents/golden.json (40) or golden-2.json (60 more).

It saves the fake PDFs through the real upload code (`ingest_document`), asks every question through `ask()` (the same
function the Ask page uses: emergency and scope check, search, answer, quote check), and measures:

- retrieval, on the answerable questions: hit@5, MRR and context recall (the share of the labelled quotes that are
  in the chunks the model was given). Project 3's `CaseScore` and `summarize` do the averaging. A chunk is relevant when
  it is from the expected document, on the expected page, and holds the labelled quote word for word. The chunks are the
  ones `ask()` gave the model: the best search's top 5 without the ones MiniLM scores under the cutoff.
- refusal accuracy: an unanswerable question should be refused, an answerable one should not.
- faithfulness and answer relevance, by the Project 3 judge (`app.rag_evals.judge`, a local model). This is the same two
  checks as RAGAS faithfulness and answer relevancy, without adding RAGAS as a dependency. A 3B judge is rough: read the
  numbers as a signal, not a grade.
- latency: seconds per question (`ask()` only, not the judge), p50 and p95.

Every question writes one eval row to the query log (ids, booleans and numbers only, never the question or the answer).
The saved result file holds ids and numbers too.

Runs only on a database whose name ends in `_eval`. It uses its own synthetic user, saves the PDFs in a temporary folder
(never `data/docs`) and deletes its documents before and after, so the golden run's rule "no documents" still holds.
q10 also needs notes: this user has none, so only its document half is scored.

    uv run --env-file .env.eval python -m app.ask_notes.evaluation.pdf_golden_run
    uv run --env-file .env.eval python -m app.ask_notes.evaluation.pdf_golden_run --limit 5     (a short try)
    uv run --env-file .env.eval python -m app.ask_notes.evaluation.pdf_golden_run \
        --questions golden-2.json
"""

import argparse
import json
import logging
import math
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from app.ask_notes import ingest_document as ingest
from app.ask_notes.answer import AskResult, ask, normalize
from app.ask_notes.best_search import warm_up
from app.ask_notes.evaluation.pdf_search import delete_documents
from app.ask_notes.pdf_check import PdfRefused
from app.ask_notes.retrieve import RetrievedChunk
from app.core.database_guard import require_eval_database
from app.core import query_log
from app.core.db import connect
from app.core.env import require_env
from app.core.model_call import ModelMissingError, ModelUnavailableError
from app.core.run_record import run_record
from app.rag_evals.cross_encoder import MODELS as RERANKERS
from app.rag_evals.harness import new_run_id
from app.rag_evals.judge import judge
from app.rag_evals.metrics import CaseScore
from app.rag_evals.metrics import summarize as retrieval_summary

logger = logging.getLogger(__name__)

FOLDER = Path("eval/redesign/documents")
GOLDEN = FOLDER / "golden.json"
QUESTION_FILES = {path.name: path for path in (GOLDEN, FOLDER / "golden-2.json")}
RESULTS = Path("eval/redesign/results")
USER = "eval-pdf-golden"  # a synthetic user: its documents are deleted before and after the run
K = 5  # chunks given to the answer, the same as the Ask page


class PageQuote(BaseModel):
    page: int
    quote: str


class Question(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    question: str
    type: str
    answerable: bool
    expected_document: str | None = None
    expected_pages: list[int] | None = None
    expected_quote: str | None = None
    expected_quotes: list[PageQuote] | None = None

    def labelled(self) -> list[tuple[int, str]]:
        """(page, quote) for every labelled place: one quote on one page, or one quote per page."""
        if self.expected_quotes:
            return [(item.page, item.quote) for item in self.expected_quotes]
        if self.expected_quote and self.expected_pages:
            return [(self.expected_pages[0], self.expected_quote)]
        return []


class SavedAnswer(BaseModel):
    """One answer with what the model was given, so a person can mark it. The PDFs are made up, so the text may be saved."""

    id: str
    question: str
    refused: bool
    answer: str
    passages: list[str]


class Row(BaseModel):
    """One question's result: ids, booleans and numbers only. No question text and no answer text."""

    id: str
    type: str
    answerable: bool
    refused: bool
    outcome: str | None  # the query log's word: answered, not_found, refused, error or timeout
    quote_check: query_log.QuoteCheck | None = None  # retried: our checks refused the first try. failed: both tries
    error: bool = False  # the model failed (after its one retry) and no answer came: the service would answer 503
    chunks_given: int
    hit: bool | None = None  # answerable questions only
    recall: float | None = None
    reciprocal_rank: float | None = None
    cited_right_page: bool | None = None  # an answer that cites the expected document and page
    faithful: bool | None = None  # None: refused, or the judge's reply was invalid
    relevant: bool | None = None  # an answerable question only: a refusal counts as not relevant
    seconds: float


class Summary(BaseModel):
    run_id: str
    embed_model: str
    answer_model: str  # the scope check and the answer
    judge_model: str
    questions: int
    answerable: int
    unanswerable: int
    hit_at_5: float
    mrr: float
    context_recall: float
    unanswerable_refused: int
    answerable_wrongly_refused: int
    quote_checks_failed: int  # questions refused because both tries failed our checks (quotes, mixed passages, links, JSON)
    errors: int  # questions where the model failed: they count as wrong calls in refusal_accuracy
    refusal_accuracy: float  # right calls (refused when unanswerable, answered when answerable) / all questions
    faithfulness: float  # faithful answers / answers the judge could check
    answers_judged: int
    answer_relevance: float  # relevant answers / answerable questions
    cited_right_page: int  # answerable questions answered with a citation to the expected document and page
    latency_p50_s: float  # the three latency numbers count every question, a failed one too (it waited for the model's retry)
    latency_p95_s: float
    latency_max_s: float
    by_type: dict[str, dict[str, float]]  # per question type: questions, hit@5 and MRR (answerable ones)


def load_questions(path: Path = GOLDEN) -> list[Question]:
    return [Question.model_validate(item) for item in json.loads(path.read_text(encoding="utf-8"))["questions"]]


def percentile(values: list[float], p: float) -> float:
    """Nearest rank: the smallest value that at least p of the values are at or under."""
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p * len(ordered)) - 1)]


def is_relevant(chunk: RetrievedChunk, question: Question, page: int, quote: str, names: dict[int, str]) -> bool:
    return (
        chunk.document_id is not None
        and names.get(chunk.document_id) == question.expected_document
        and chunk.page == page
        and normalize(quote) in normalize(chunk.text)
    )


def score_chunks(question: Question, chunks: list[RetrievedChunk], names: dict[int, str]) -> CaseScore:
    """hit@5, recall and reciprocal rank of the chunks the model was given, against the labelled quotes."""
    labelled = question.labelled()
    top = chunks[:K]
    found = [pq for pq in labelled if any(is_relevant(c, question, *pq, names) for c in top)]
    first = next((rank for rank, c in enumerate(top, start=1) if any(is_relevant(c, question, *pq, names) for pq in labelled)), None)
    return CaseScore(
        hit=first is not None,
        recall=len(found) / len(labelled) if labelled else 0.0,
        reciprocal_rank=0.0 if first is None else 1 / first,
    )


def cited_right_page(question: Question, result: AskResult, names: dict[int, str]) -> bool:
    return any(
        c.document_id is not None and names.get(c.document_id) == question.expected_document and c.page in (question.expected_pages or [])
        for c in result.citations
    )


def chunks_seen(chunk_ids: list[int]) -> list[RetrievedChunk]:
    """The chunks `ask()` gave the model, in its order. The ids come from this user's own search, so nothing of another
    user's is read."""
    if not chunk_ids:
        return []
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, note_id, document_id, position, text, page FROM chunks WHERE id = ANY(%s)", (chunk_ids,)
        ).fetchall()
    by_id = {row[0]: row for row in rows}
    return [
        RetrievedChunk(chunk_id=i, note_id=by_id[i][1], document_id=by_id[i][2], position=by_id[i][3], text=by_id[i][4],
                       score=0.0, body_part=None, severity=None, note_date=None, page=by_id[i][5])
        for i in chunk_ids
        if i in by_id
    ]


def run_question(question: Question, embed_model: str, run_id: str, names: dict[int, str], judge_model: str | None,
                 answer_model: str | None = None, answers: list[SavedAnswer] | None = None) -> Row:
    """One question through ask(), scored and judged, logged as one eval row (the row's total time includes the judge).
    answers: the answer's text is added to it."""
    with query_log.tracing("eval", user_id=USER) as trace:
        trace.run_id, trace.case_id, trace.search_mode, trace.k = run_id, question.id, "best", K
        start = time.perf_counter()
        failed = False
        try:
            result = ask(question.question, embed_model, None, K, user_id=USER, model=answer_model)
        except ModelMissingError:  # it would fail every question: a setup mistake, never a score
            raise
        except ModelUnavailableError as error:  # one bad model reply must not stop the other questions
            failed = True
            result = AskResult(answer="", citations=[], refused=False)
            trace.outcome = query_log.failure_outcome(error)
        seconds = time.perf_counter() - start
        chunks = chunks_seen(trace.chunk_ids)  # the search ran before the model failed, so retrieval is still scored
        if answers is not None and not failed:
            answers.append(SavedAnswer(id=question.id, question=question.question, refused=result.refused, answer=result.answer,
                                       passages=[chunk.text for chunk in chunks]))
        score = score_chunks(question, chunks, names) if question.answerable else None
        verdict = None
        if not result.refused and not failed:
            try:
                verdict = judge(question.question, chunks, result.answer, judge_model)
            except ModelMissingError:
                raise
            except ModelUnavailableError:
                logger.warning("the judge model failed for %s", question.id)
        faithful = verdict.faithful if verdict else None
        if result.refused or failed:
            relevant = False if question.answerable else None
        else:
            relevant = verdict.relevant if verdict else None
        trace.hit, trace.recall, trace.reciprocal_rank = (score.hit, score.recall, score.reciprocal_rank) if score else (None, None, None)
        trace.faithful, trace.answer_relevant = faithful, relevant
        outcome = trace.outcome
    return Row(
        id=question.id, type=question.type, answerable=question.answerable, refused=result.refused, outcome=outcome,
        quote_check=trace.quote_check, error=failed,
        chunks_given=len(chunks), hit=score.hit if score else None, recall=score.recall if score else None,
        reciprocal_rank=score.reciprocal_rank if score else None,
        cited_right_page=cited_right_page(question, result, names) if question.answerable and not result.refused and not failed else None,
        faithful=faithful, relevant=relevant, seconds=round(seconds, 2),
    )


def summarise(rows: list[Row], run_id: str, embed_model: str, judge_model: str, answer_model: str) -> Summary:
    answerable = [r for r in rows if r.answerable]
    unanswerable = [r for r in rows if not r.answerable]
    scores = [CaseScore(hit=bool(r.hit), recall=r.recall or 0.0, reciprocal_rank=r.reciprocal_rank or 0.0) for r in answerable]
    retrieval = retrieval_summary(scores)
    judged = [r for r in rows if r.faithful is not None]
    right_calls = sum(r.refused for r in unanswerable) + sum(not r.refused and not r.error for r in answerable)
    seconds = [r.seconds for r in rows]
    by_type: dict[str, dict[str, float]] = {}
    for kind in sorted({r.type for r in answerable}):
        group = [r for r in answerable if r.type == kind]
        summary = retrieval_summary([CaseScore(hit=bool(r.hit), recall=r.recall or 0.0, reciprocal_rank=r.reciprocal_rank or 0.0) for r in group])
        by_type[kind] = {"questions": len(group), "hit_at_5": round(summary.hit_rate, 3), "mrr": round(summary.mrr, 3)}
    return Summary(
        run_id=run_id, embed_model=embed_model, answer_model=answer_model, judge_model=judge_model,
        questions=len(rows), answerable=len(answerable),
        unanswerable=len(unanswerable), hit_at_5=retrieval.hit_rate, mrr=retrieval.mrr, context_recall=retrieval.recall,
        unanswerable_refused=sum(r.refused for r in unanswerable), answerable_wrongly_refused=sum(r.refused for r in answerable),
        quote_checks_failed=sum(r.quote_check == "failed" for r in rows), errors=sum(r.error for r in rows),
        refusal_accuracy=right_calls / len(rows) if rows else 0.0,
        faithfulness=sum(bool(r.faithful) for r in judged) / len(judged) if judged else 0.0, answers_judged=len(judged),
        answer_relevance=sum(bool(r.relevant) for r in answerable) / len(answerable) if answerable else 0.0,
        cited_right_page=sum(bool(r.cited_right_page) for r in answerable),
        latency_p50_s=percentile(seconds, 0.5), latency_p95_s=percentile(seconds, 0.95), latency_max_s=max(seconds, default=0.0),
        by_type=by_type,
    )


def upload_all(embed_model: str) -> dict[int, str]:
    """Save every fake PDF the way the upload does. Returns document id -> file name. A refused file is named and skipped."""
    names: dict[int, str] = {}
    for path in sorted(FOLDER.glob("*.pdf")):
        start = time.perf_counter()
        try:
            result = ingest.ingest_document(path.read_bytes(), path.name, embed_model, USER)
        except PdfRefused as refused:
            print(f"refused  {path.name}: {refused.code}", flush=True)
            continue
        names[result.document.id] = path.name
        print(f"saved    {path.name}: {result.chunks} chunks, {time.perf_counter() - start:.1f}s", flush=True)
    return names


@contextmanager
def saved_pdfs(embed_model: str, answer_model: str | None = None) -> Iterator[dict[int, str]]:
    """The fake PDFs saved for the run's own user and the models warm; everything is deleted again after, on a failure too."""
    original_dir = ingest.DOCS_DIR
    delete_documents(USER)
    try:
        with tempfile.TemporaryDirectory() as folder:
            ingest.DOCS_DIR = Path(folder)  # never data/docs
            names = upload_all(embed_model)
            warm_up()  # MiniLM loads once; the first question should not pay for it
            # the language model loads once too (not logged)
            ask("What did my doctor say?", embed_model, None, K, user_id=USER, model=answer_model)
            yield names
    finally:
        ingest.DOCS_DIR = original_dir
        delete_documents(USER)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Score the Medical PDFs golden set.")
    parser.add_argument("--questions", choices=QUESTION_FILES, default=GOLDEN.name, help="the question file (default: golden.json)")
    parser.add_argument("--limit", type=int, help="only the first N questions (a short try)")
    parser.add_argument("--model", help="the model for the scope check and the answer (default: LLM_MODEL). The judge and the "
                        "reading of the PDFs' fields keep LLM_MODEL")
    parser.add_argument("--judge-model", help="the model that judges (default: LLM_MODEL)")
    parser.add_argument("--save-answers", action="store_true", help="also save each answer's text, in a second file (-answers.json)")
    args = parser.parse_args(argv)

    require_eval_database()
    question_file = QUESTION_FILES[args.questions]
    embed_model = require_env("EMBED_MODEL")
    judge_model = args.judge_model or require_env("LLM_MODEL")
    answer_model = args.model or require_env("LLM_MODEL")
    run_id = new_run_id("pdf-golden")
    made_with = run_record([question_file, *FOLDER.glob("*.pdf")], rerankers=[RERANKERS["minilm"]], judge_model=judge_model,
                           answer_model=answer_model)
    questions = load_questions(question_file)[: args.limit]
    rows = []
    answers: list[SavedAnswer] | None = [] if args.save_answers else None
    with saved_pdfs(embed_model, answer_model) as names:
        for question in questions:
            row = run_question(question, embed_model, run_id, names, judge_model, answer_model, answers)
            rows.append(row)
            print(f"{row.id} {row.type:<22} {row.outcome or '-':<9} hit={row.hit} rr={row.reciprocal_rank} "
                  f"faithful={row.faithful} relevant={row.relevant} {row.seconds}s", flush=True)

    summary = summarise(rows, run_id, embed_model, judge_model, answer_model)
    print(json.dumps(summary.model_dump(), indent=2))
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"pdf-{question_file.stem}-{datetime.now():%Y%m%d-%H%M}.json"
    saved = {"questions": question_file.name, "summary": summary.model_dump(), "made_with": made_with, "rows": [r.model_dump() for r in rows]}
    path.write_text(json.dumps(saved, indent=2) + "\n", encoding="utf-8")
    print(f"Saved {path}")
    if answers is not None:
        answers_path = path.with_name(f"{path.stem}-answers.json")
        texts = {"questions": question_file.name, "run_id": run_id, "answers": [a.model_dump() for a in answers]}
        answers_path.write_text(json.dumps(texts, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Saved {answers_path}")


if __name__ == "__main__":
    main()
