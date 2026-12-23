import pydantic
import pytest

from app.ask_notes.evaluation import rerank_cutoff
from app.ask_notes.evaluation.rerank_cutoff import (
    Scores,
    best_relevant_score,
    best_score,
    collect,
    keeps_every_good,
    note_bad_questions,
    split_pdf_questions,
    sweep,
)
from app.ask_notes.retrieve import RetrievedChunk
from app.rag_evals.golden import load_golden, load_notes
from app.core.search_filters import SearchFilters


def chunk(chunk_id: int, score: float) -> RetrievedChunk:
    return RetrievedChunk(chunk_id=chunk_id, note_id=1, position=0, start=0, end=1, text="x", score=score, body_part=None, severity=None, note_date=None)


def test_a_good_question_counts_by_its_best_relevant_chunk_not_by_a_better_wrong_one() -> None:
    chunks = [chunk(1, 3.0), chunk(2, -4.0), chunk(3, -6.0)]
    assert best_relevant_score(chunks, [False, True, True]) == -4.0
    assert best_relevant_score(chunks, [False, False, False]) is None


def test_only_the_top_five_count() -> None:
    chunks = [chunk(i, float(-i)) for i in range(7)]
    assert best_relevant_score(chunks, [False] * 5 + [True, True]) is None


def test_a_bad_question_counts_by_the_best_score_of_its_top_five_and_nothing_found_is_the_lowest() -> None:
    assert best_score([chunk(1, -8.0), chunk(2, -3.0)]) == -3.0
    assert best_score([]) == float("-inf")


def test_a_cutoff_keeps_a_good_question_at_its_score_and_refuses_a_bad_one_under_it() -> None:
    scores = Scores(good=[-5.0, -2.0], missed=1, bad=[-9.0, -5.0, float("-inf")])
    rows = {row.cutoff: row for row in sweep(scores, [-9.5, -5.0, -4.0])}
    assert (rows[-9.5].good_kept, rows[-9.5].bad_refused) == (2, 1)  # only "nothing found" is under -9.5
    assert (rows[-5.0].good_kept, rows[-5.0].bad_refused) == (2, 2)  # a score equal to the cutoff stays
    assert (rows[-4.0].good_kept, rows[-4.0].bad_refused) == (1, 3)


def test_the_rule_gives_the_highest_one_that_keeps_every_good_question_found() -> None:
    scores = Scores(good=[-5.0, -2.0], missed=0, bad=[-9.0])
    rows = sweep(scores, [-9.0, -6.0, -5.0, -4.0])
    assert keeps_every_good(rows, len(scores.good)).cutoff == -5.0


def test_collect_scores_good_questions_by_their_relevant_chunk_and_bad_ones_by_their_top_score(monkeypatch: pytest.MonkeyPatch) -> None:
    first = load_golden()[0]
    note_ids = {key: number for number, key in enumerate(load_notes(), start=1)}
    right = chunk(1, 2.0).model_copy(update={"note_id": note_ids[first.relevant[0].note], "text": first.relevant[0].passage})
    monkeypatch.setattr(rerank_cutoff, "with_exact_filters", lambda *args: None)

    class Fake:
        name = "fake"

        def search(self, question: str, top_k: int, filters: SearchFilters | None = None) -> list[RetrievedChunk]:
            return [right] if question == first.question else []

    scores = collect(Fake(), note_ids, [], [])
    assert scores.good == [2.0] and scores.missed == len(load_golden()) - 1
    assert scores.bad and all(s == float("-inf") for s in scores.bad)  # nothing came back for any bad question


def record(answerable: object, question: str = "Q?") -> dict[str, object]:
    return {"id": "q1", "question": question, "answerable": answerable, "expected_document": "a.pdf", "expected_pages": [1]}


def test_the_pdf_questions_are_split_by_a_real_true_or_false() -> None:
    good, bad = split_pdf_questions([record(True, "A?"), record(False, "B?")])
    assert [q.question for q in good] == ["A?"] and bad == ["B?"]


def test_a_string_for_answerable_is_an_error_not_a_good_question() -> None:
    with pytest.raises(pydantic.ValidationError):
        split_pdf_questions([record("false")])


def test_the_note_questions_must_be_a_list_of_strings() -> None:
    assert note_bad_questions('["a", "b"]') == ["a", "b"]
    with pytest.raises(pydantic.ValidationError):
        note_bad_questions('["a", 3]')
    with pytest.raises(pydantic.ValidationError):
        note_bad_questions('{"a": 1}')
