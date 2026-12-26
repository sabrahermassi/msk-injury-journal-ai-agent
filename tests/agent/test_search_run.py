import json
from datetime import date
from pathlib import Path

import pytest

from app.agent import search_run
from app.agent.search_run import Found, Marked, Passage, first_rank, group_of, load_marked, measure, report
from app.agent.truth_run import Question
from app.ask_notes import answer as ask_notes
from app.ask_notes.retrieve import RetrievedChunk

TITLES = {7: "05-mri-lumbar.pdf"}
NOTE = Passage(source="note 2022-04-03", text="rolled my right ankle")
SCAN = Passage(source="05-mri-lumbar", text="disc bulge")
QUESTION = Question(type="fact", q="What?", true="x", source=[], expect="answer", must=[], never=[])


def chunk(text: str, document_id: int | None = None) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=1, note_id=None if document_id else 3, document_id=document_id, position=0, text=text, score=1.0,
        body_part=None, severity=None, note_date=date(2022, 4, 3),
    )


def test_a_fact_is_ranked_by_the_first_passage_of_the_right_source() -> None:
    chunks = [chunk("A disc  bulge."), chunk("Small disc\nbulge.", 7)]
    assert first_rank(chunks, [SCAN], TITLES) == 2
    assert first_rank(chunks, [NOTE], TITLES) is None


@pytest.mark.parametrize(("facts", "group"), [([[NOTE]], "typed notes"), ([[SCAN]], "PDFs"), ([[NOTE], [SCAN]], "both")])
def test_questions_are_grouped_by_where_their_facts_are(facts: list[list[Passage]], group: str) -> None:
    assert group_of(Marked(number=1, q="?", facts=facts)) == group


def test_marks_that_no_longer_match_the_questions_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "passages.json"
    path.write_text(json.dumps([{"number": 1, "q": "Old?", "facts": []}]), encoding="utf-8")
    with pytest.raises(ValueError, match="no longer matches"):
        load_marked(path, [QUESTION])


def test_both_lists_are_scored_and_the_whole_pdf_step_is_put_back(monkeypatch: pytest.MonkeyPatch) -> None:
    whole = lambda chunks, embed_model, user_id: [*chunks, chunk("disc bulge", 7)]  # noqa: E731
    monkeypatch.setattr(ask_notes, "with_whole_short_documents", whole)
    monkeypatch.setattr(search_run, "ranked_chunks", lambda *args: [chunk("title", 7)])
    monkeypatch.setattr(
        ask_notes, "search_chunks",
        lambda question, model, filters, top_k, user_id: getattr(ask_notes, "with_whole_short_documents")([], model, user_id),
    )
    found = measure(Marked(number=1, q="What?", facts=[[SCAN]]), "What?", "m", "u", TITLES, [])
    assert (found.ranked, found.given, found.given_without_whole, found.passages) == ([None], [True], [False], 1)
    assert getattr(ask_notes, "with_whole_short_documents") is whole


def test_a_question_with_one_of_two_facts_counts_half() -> None:
    found = Found(number=2, question="Both?", group="PDFs", ranked=[2, None], given=[True, False],
                  given_without_whole=[False, False], passages=5)
    text = report([found])
    assert next(line for line in text.splitlines() if line.startswith("all")).split() == ["all", "1", "0%", "50%", "50%", "50%", "0%"]
    assert "#2 1/2 Both?" in text
