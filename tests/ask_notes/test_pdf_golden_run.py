"""The PDF golden run's scoring, with the models faked: no Ollama, and the database is only touched by the query log."""

import json
from pathlib import Path
from typing import Any

import pytest

from app.ask_notes import answer, input_check
from app.ask_notes import ingest_document as ingest
from app.ask_notes.answer import AskResult, Citation
from app.ask_notes.evaluation import pdf_golden_run as run
from app.ask_notes.retrieve import RetrievedChunk
from app.core import query_log, run_record
from app.rag_evals import judge as judge_module
from app.rag_evals.judge import Verdict

NAMES = {7: "01-knee-consultation.pdf", 8: "03-lab-results.pdf"}


def chunk(chunk_id: int, document: int, page: int, text: str) -> RetrievedChunk:
    return RetrievedChunk(chunk_id=chunk_id, document_id=document, position=0, text=text, score=0.9, body_part=None,
                          severity=None, note_date=None, page=page)


def question(**changes: object) -> run.Question:
    base: dict[str, object] = {
        "id": "q1", "question": "What was the plan?", "type": "meaning", "answerable": True,
        "expected_document": "01-knee-consultation.pdf", "expected_pages": [1], "expected_quote": "Return in four weeks.",
    }
    return run.Question.model_validate({**base, **changes})


def test_the_real_golden_file_loads_with_40_questions_and_labels_for_the_answerable_ones() -> None:
    questions = run.load_questions()
    assert len(questions) == 40
    assert all(q.labelled() for q in questions if q.answerable)
    assert not any(q.labelled() for q in questions if not q.answerable)


def test_a_chunk_from_the_right_document_and_page_with_the_quote_is_a_hit_at_its_place() -> None:
    chunks = [chunk(1, 8, 1, "Ferritin 57"), chunk(2, 7, 1, "Plan: Return  in four\nweeks. Start physiotherapy.")]
    score = run.score_chunks(question(), chunks, NAMES)
    assert (score.hit, score.recall, score.reciprocal_rank) == (True, 1.0, 0.5)  # line breaks do not matter


@pytest.mark.parametrize("other", [chunk(1, 8, 1, "Return in four weeks."), chunk(1, 7, 2, "Return in four weeks."),
                                   chunk(1, 7, 1, "Return in six weeks.")])
def test_the_wrong_document_the_wrong_page_or_a_missing_quote_is_not_a_hit(other: RetrievedChunk) -> None:
    score = run.score_chunks(question(), [other], NAMES)
    assert (score.hit, score.recall, score.reciprocal_rank) == (False, 0.0, 0.0)


def test_a_question_with_two_labelled_pages_has_recall_one_half_when_only_one_is_found() -> None:
    two = question(expected_pages=[1, 2], expected_quote=None,
                   expected_quotes=[{"page": 1, "quote": "first quote"}, {"page": 2, "quote": "second quote"}])
    score = run.score_chunks(two, [chunk(1, 7, 2, "the second quote is here")], NAMES)
    assert (score.hit, score.recall, score.reciprocal_rank) == (True, 0.5, 1.0)


def test_only_the_first_five_chunks_count() -> None:
    chunks = [chunk(n, 8, 1, "nothing") for n in range(1, 6)] + [chunk(6, 7, 1, "Return in four weeks.")]
    assert run.score_chunks(question(), chunks, NAMES).hit is False


def test_a_citation_to_the_expected_document_and_page_is_the_right_page() -> None:
    def cited(document: int, page: int) -> AskResult:
        return AskResult(answer="x", refused=False, citations=[Citation(document_id=document, chunk_id=1, quote="q", page=page)])

    assert run.cited_right_page(question(), cited(7, 1), NAMES) is True
    assert run.cited_right_page(question(), cited(7, 2), NAMES) is False
    assert run.cited_right_page(question(), cited(8, 1), NAMES) is False


def test_percentile_is_the_nearest_rank() -> None:
    values = [float(n) for n in range(1, 21)]
    assert run.percentile(values, 0.5) == 10.0 and run.percentile(values, 0.95) == 19.0 and run.percentile([], 0.95) == 0.0


def row(**changes: object) -> run.Row:
    base: dict[str, object] = {"id": "q1", "type": "meaning", "answerable": True, "refused": False, "outcome": "answered",
                               "chunks_given": 5, "hit": True, "recall": 1.0, "reciprocal_rank": 1.0, "cited_right_page": True,
                               "faithful": True, "relevant": True, "seconds": 2.0}
    return run.Row.model_validate({**base, **changes})


def test_the_summary_counts_hits_refusals_and_the_slowest_5_percent() -> None:
    rows = [
        row(id="a1"),
        row(id="a2", hit=False, recall=0.0, reciprocal_rank=0.0, faithful=False, relevant=False, cited_right_page=False, seconds=4.0),
        row(id="a3", refused=True, outcome="not_found", hit=False, recall=0.0, reciprocal_rank=0.0, faithful=None, relevant=False,
            cited_right_page=None, seconds=1.0),
        row(id="u1", answerable=False, type="unanswerable", refused=True, outcome="not_found", hit=None, recall=None,
            reciprocal_rank=None, cited_right_page=None, faithful=None, relevant=None, seconds=1.0),
        row(id="u2", answerable=False, type="unanswerable", hit=None, recall=None, reciprocal_rank=None, cited_right_page=None,
            faithful=True, relevant=None, seconds=3.0),
    ]
    summary = run.summarise(rows, "run", "embed", "judge", "answer")
    assert (summary.questions, summary.answerable, summary.unanswerable) == (5, 3, 2)
    assert summary.hit_at_5 == pytest.approx(1 / 3) and summary.mrr == pytest.approx(1 / 3)
    assert (summary.unanswerable_refused, summary.answerable_wrongly_refused) == (1, 1)
    assert summary.refusal_accuracy == pytest.approx(3 / 5)  # u1 refused and a1, a2 answered are right; a3 and u2 are wrong
    assert summary.faithfulness == pytest.approx(2 / 3) and summary.answers_judged == 3  # a1, u2 yes; a2 no
    assert summary.answer_relevance == pytest.approx(1 / 3)  # a1 only: a refusal counts as not relevant
    assert summary.cited_right_page == 1
    assert (summary.latency_p50_s, summary.latency_p95_s, summary.latency_max_s) == (2.0, 4.0, 4.0)
    assert summary.by_type["meaning"] == {"questions": 3, "hit_at_5": 0.333, "mrr": 0.333}


def test_the_run_refuses_a_database_that_does_not_end_in_eval(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pw@localhost:5432/injury")
    with pytest.raises(SystemExit):
        run.main([])


def test_one_question_is_asked_scored_judged_and_keeps_no_text(
    monkeypatch: pytest.MonkeyPatch, saved_traces: list[query_log.QueryTrace]
) -> None:
    seen = [chunk(1, 7, 1, "Return in four weeks. Start physiotherapy.")]
    given = AskResult(answer="Return in four weeks.", refused=False,
                       citations=[Citation(document_id=7, chunk_id=1, quote="Return in four weeks.", page=1)])
    monkeypatch.setattr(run, "ask", lambda *args, **kwargs: given)
    monkeypatch.setattr(run, "chunks_seen", lambda ids: seen)
    monkeypatch.setattr(run, "judge", lambda *args, **kwargs: Verdict(faithful=True, relevant=True))
    result = run.run_question(question(), "embed", "run-1", NAMES, None)
    assert (result.hit, result.reciprocal_rank, result.faithful, result.relevant, result.cited_right_page) == (True, 1.0, True, True, True)
    assert "physiotherapy" not in result.model_dump_json() and "Return" not in result.model_dump_json()
    [logged] = saved_traces  # one eval row per question, with the scores and the verdict
    assert (logged.feature, logged.user_id, logged.run_id, logged.case_id, logged.k) == ("eval", run.USER, "run-1", "q1", 5)
    assert (logged.hit, logged.reciprocal_rank, logged.faithful, logged.answer_relevant) == (True, 1.0, True, True)


def test_the_chosen_model_does_the_scope_check_and_the_answer_and_not_the_judge(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str | None]] = []

    def fake_chat(who: str, reply: str) -> object:
        def chat(messages: object, model: str | None = None, max_tokens: int | None = None) -> str:
            calls.append((who, model))
            return reply
        return chat

    not_in_passage = '{"found": true, "answer": "Rest.", "quotes": [{"chunkId": 1, "text": "Rest for a week."}]}'
    monkeypatch.setattr(input_check, "chat", fake_chat("scope", '{"scope": "in_scope"}'))
    monkeypatch.setattr(answer, "chat", fake_chat("answer", not_in_passage))
    monkeypatch.setattr(judge_module, "chat", fake_chat("judge", '{"claims": [{"claim": "x", "supported": true}], "relevant": true}'))
    passage = chunk(1, 7, 1, "Return in four weeks.")
    monkeypatch.setattr(answer, "search_chunks", lambda *args: [passage])
    monkeypatch.setattr(run, "chunks_seen", lambda ids: [passage])
    refused = run.run_question(question(), "embed", "run-1", NAMES, "small", "big")
    assert calls == [("scope", "big"), ("answer", "big"), ("answer", "big")]
    assert (refused.refused, refused.quote_check) == (True, "failed")

    calls.clear()
    monkeypatch.setattr(answer, "chat", fake_chat("answer", not_in_passage.replace("Rest for a week.", "Return in four weeks.")))
    answered = run.run_question(question(), "embed", "run-1", NAMES, "small", "big")
    assert calls == [("scope", "big"), ("answer", "big"), ("judge", "small")]
    assert (answered.refused, answered.quote_check) == (False, "passed")
    assert run.summarise([refused, answered], "run", "embed", "small", "big").quote_checks_failed == 1


def test_the_pdf_fields_are_read_with_the_default_model(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """--model reaches the warm-up question, never the upload."""
    uploads: list[tuple[object, ...]] = []
    asked: list[object] = []

    def upload(*args: object) -> dict[int, str]:
        uploads.append(args)
        return NAMES

    monkeypatch.setattr(run, "delete_documents", lambda user: None)
    monkeypatch.setattr(run, "upload_all", upload)
    monkeypatch.setattr(run, "warm_up", lambda: None)
    monkeypatch.setattr(run, "ask", lambda *args, **kwargs: asked.append(kwargs["model"]))
    with run.saved_pdfs("embed", "big") as names:
        assert names == NAMES
    assert uploads == [("embed",)] and asked == ["big"]


def test_a_refused_unanswerable_question_is_not_judged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run, "ask", lambda *args, **kwargs: AskResult(answer="I could not find that in your notes.", refused=True, citations=[]))
    monkeypatch.setattr(run, "chunks_seen", lambda ids: [])

    def never(*args: object, **kwargs: object) -> Verdict:
        raise AssertionError("a refusal makes no claim: the judge must not run")

    monkeypatch.setattr(run, "judge", never)
    unanswerable = question(id="q38", type="unanswerable", answerable=False, expected_document=None, expected_pages=None,
                            expected_quote=None)
    result = run.run_question(unanswerable, "embed", "run-1", NAMES, None)
    assert (result.refused, result.hit, result.faithful, result.relevant) == (True, None, None, None)


def test_a_model_failure_on_one_question_is_recorded_as_an_error_and_the_run_goes_on(
    monkeypatch: pytest.MonkeyPatch, saved_traces: list[query_log.QueryTrace]
) -> None:
    from app.core.model_call import ModelUnavailableError

    def failing(*args: object, **kwargs: object) -> AskResult:
        raise ModelUnavailableError("The language model is not responding. Is Ollama running?")

    monkeypatch.setattr(run, "ask", failing)
    monkeypatch.setattr(run, "chunks_seen", lambda ids: [chunk(1, 7, 1, "Return in four weeks.")])
    result = run.run_question(question(), "embed", "run-1", NAMES, None)
    assert (result.error, result.refused, result.faithful, result.relevant, result.cited_right_page) == (True, False, None, False, None)
    assert result.hit is True  # the search ran before the model failed
    assert saved_traces[0].outcome == "error"
    summary = run.summarise([result, row(id="u1", answerable=False, type="unanswerable", refused=True, hit=None, recall=None,
                                         reciprocal_rank=None, cited_right_page=None, faithful=None, relevant=None)],
                            "run", "embed", "judge", "answer")
    assert summary.errors == 1 and summary.refusal_accuracy == pytest.approx(1 / 2)  # the error is a wrong call


def test_the_answers_text_is_kept_only_when_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run, "ask", lambda *args, **kwargs: AskResult(answer="Return in four weeks.", refused=False, citations=[]))
    monkeypatch.setattr(run, "chunks_seen", lambda ids: [chunk(1, 7, 1, "The passage.")])
    monkeypatch.setattr(run, "judge", lambda *args, **kwargs: None)
    answers: list[run.SavedAnswer] = []
    run.run_question(question(), "embed", "run-1", NAMES, None, None, answers)
    assert [(a.id, a.answer, a.refused, a.passages) for a in answers] == [(question().id, "Return in four weeks.", False, ["The passage."])]
    run.run_question(question(), "embed", "run-1", NAMES, None)
    assert len(answers) == 1


def test_a_judge_failure_leaves_the_verdict_empty_but_keeps_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.model_call import ModelUnavailableError

    def failing_judge(*args: object, **kwargs: object) -> Verdict:
        raise ModelUnavailableError("down")

    monkeypatch.setattr(run, "ask", lambda *args, **kwargs: AskResult(answer="Return in four weeks.", refused=False, citations=[]))
    monkeypatch.setattr(run, "chunks_seen", lambda ids: [])
    monkeypatch.setattr(run, "judge", failing_judge)
    result = run.run_question(question(), "embed", "run-1", NAMES, None)
    assert (result.error, result.refused, result.faithful, result.relevant) == (False, False, None, None)


@pytest.mark.parametrize("missing", ["ask", "judge"])
def test_a_model_that_is_not_installed_stops_the_run(missing: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every question would fail the same way: saved, that would look like a score of 0."""
    from app.core.model_call import ModelMissingError

    def not_installed(*args: object, **kwargs: object) -> None:
        raise ModelMissingError("The language model is not installed.")

    monkeypatch.setattr(run, "ask", lambda *args, **kwargs: AskResult(answer="Return in four weeks.", refused=False, citations=[]))
    monkeypatch.setattr(run, "chunks_seen", lambda ids: [])
    monkeypatch.setattr(run, missing, not_installed)
    with pytest.raises(ModelMissingError):
        run.run_question(question(), "embed", "run-1", NAMES, None)


class FakeConnection:
    """Stands in for the database: returns the rows it was given, and records the SQL it was asked."""

    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows
        self.asked: list[tuple[str, object]] = []

    def __enter__(self) -> "FakeConnection":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params: object = None) -> "FakeConnection":
        self.asked.append((sql, params))
        return self

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows


def test_chunks_seen_keeps_the_models_order_skips_missing_ids_and_asks_nothing_for_no_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = FakeConnection([(2, None, 7, 0, "second", 3), (1, None, 7, 1, "first", 1)])
    monkeypatch.setattr(run, "connect", lambda: connection)
    seen = run.chunks_seen([1, 9, 2])  # 9 is not in the database any more
    assert [(c.chunk_id, c.document_id, c.page, c.text) for c in seen] == [(1, 7, 1, "first"), (2, 7, 3, "second")]
    assert connection.asked[0][1] == ([1, 9, 2],)  # the ids are a parameter, never part of the SQL text

    untouched = FakeConnection([])
    monkeypatch.setattr(run, "connect", lambda: untouched)
    assert run.chunks_seen([]) == [] and untouched.asked == []


def test_upload_all_maps_saved_documents_to_their_names_and_skips_a_refused_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from types import SimpleNamespace

    from app.ask_notes.pdf_check import PdfRefused

    for name in ("a.pdf", "b.pdf", "c.pdf"):
        (tmp_path / name).write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(run, "FOLDER", tmp_path)
    ids = {"a.pdf": 11, "c.pdf": 13}

    def fake_ingest(data: bytes, name: str, embed_model: str, user_id: str) -> object:
        assert user_id == run.USER  # only the run's own user
        if name == "b.pdf":
            raise PdfRefused("no_text")
        return SimpleNamespace(document=SimpleNamespace(id=ids[name]), chunks=4)

    monkeypatch.setattr(ingest, "ingest_document", fake_ingest)
    assert run.upload_all("embed") == {11: "a.pdf", 13: "c.pdf"}
    assert "refused  b.pdf: no_text" in capsys.readouterr().out


def test_the_run_deletes_its_documents_before_and_after_even_when_it_fails_and_writes_one_result_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    deleted: list[str] = []
    original_dir = ingest.DOCS_DIR
    monkeypatch.setenv("EMBED_MODEL", "embed")
    monkeypatch.setenv("LLM_MODEL", "llm")
    monkeypatch.setattr(run, "require_eval_database", lambda: None)
    monkeypatch.setattr(run, "delete_documents", deleted.append)
    monkeypatch.setattr(run, "upload_all", lambda embed_model: NAMES)
    monkeypatch.setattr(run, "warm_up", lambda: None)
    monkeypatch.setattr(run, "ask", lambda *args, **kwargs: AskResult(answer="", refused=True, citations=[]))
    monkeypatch.setattr(run, "RESULTS", tmp_path)
    monkeypatch.setattr(run_record, "model_digests", lambda names: {name: "sha" for name in names})
    monkeypatch.setattr(run_record, "git_commit", lambda: "abc123")

    def fake_run_question(question: run.Question, *args: Any) -> run.Row:
        if args[-1] is not None:
            args[-1].append(run.SavedAnswer(id=question.id, question=question.question, refused=False, answer="An answer.", passages=[]))
        return row(id=question.id, type=question.type, answerable=question.answerable)

    monkeypatch.setattr(run, "run_question", fake_run_question)
    run.main(["--limit", "3", "--judge-model", "judge", "--model", "big"])
    assert deleted == [run.USER, run.USER] and ingest.DOCS_DIR == original_dir
    [saved] = list(tmp_path.glob("pdf-golden-*.json"))
    result = json.loads(saved.read_text(encoding="utf-8"))
    assert result["summary"]["questions"] == 3 and [r["id"] for r in result["rows"]] == ["q01", "q02", "q03"]
    made = result["made_with"]
    assert "eval/redesign/documents/golden.json" in made["question_files"]
    assert "eval/redesign/documents/01-knee-consultation.pdf" in made["question_files"]  # the run reads the PDFs too
    assert made["git_commit"] == "abc123" and made["model_digests"]["judge"] == "sha" and made["model_digests"]["llm"] == "sha"
    assert list(made["rerankers"].values()) == ["version not recorded"]

    assert result["questions"] == "golden.json"
    assert (result["summary"]["answer_model"], result["summary"]["judge_model"]) == ("big", "judge")
    assert made["models"]["ANSWER_MODEL"] == "big" and made["models"]["LLM_MODEL"] == "llm"

    run.main(["--limit", "2", "--questions", "golden-2.json"])
    [second] = list(tmp_path.glob("pdf-golden-2-*.json"))  # its own file, so the two sets are never mixed
    result = json.loads(second.read_text(encoding="utf-8"))
    assert result["questions"] == "golden-2.json" and [r["id"] for r in result["rows"]] == ["q41", "q42"]
    assert "eval/redesign/documents/golden-2.json" in result["made_with"]["question_files"]
    assert "eval/redesign/documents/golden.json" not in result["made_with"]["question_files"]

    assert not list(tmp_path.glob("*-answers.json"))  # the text is saved only with the option
    run.main(["--limit", "1", "--questions", "golden-2.json", "--save-answers"])
    [texts] = list(tmp_path.glob("pdf-golden-2-*-answers.json"))
    assert [a["answer"] for a in json.loads(texts.read_text(encoding="utf-8"))["answers"]] == ["An answer."]

    deleted.clear()

    def explode(question: run.Question, *args: object) -> run.Row:
        raise RuntimeError("boom")

    monkeypatch.setattr(run, "run_question", explode)
    with pytest.raises(RuntimeError):
        run.main(["--limit", "1"])
    assert deleted == [run.USER, run.USER] and ingest.DOCS_DIR == original_dir  # cleaned up on a failure too
