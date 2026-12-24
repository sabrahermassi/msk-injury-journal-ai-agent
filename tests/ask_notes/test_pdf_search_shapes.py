"""A chunk and a citation can be a note's or a PDF's: the shapes, the prompt label and what the memory keeps. No database."""

from datetime import date

import pytest
from pydantic import ValidationError

from app.agent.router import unique, with_sources
from app.agent.tools import quote_lines
from app.ask_notes.answer import Citation, Quote, build_messages, find_bad_quotes, make_citations, passage_label
from app.ask_notes.retrieve import RetrievedChunk

DAY = date(2024, 3, 12)


def note_chunk(**changes: object) -> RetrievedChunk:
    base: dict[str, object] = dict(chunk_id=1, note_id=7, position=0, start=10, end=40, text="Knee pain after running.", score=0.9,
                                   body_part="knee", severity=4, note_date=date(2026, 3, 3))
    return RetrievedChunk.model_validate({**base, **changes})


def pdf_chunk(**changes: object) -> RetrievedChunk:
    base: dict[str, object] = dict(chunk_id=2, document_id=3, position=1, text="Suspected medial meniscus strain of the left knee.",
                                   score=0.8, body_part="left knee", severity=None, note_date=DAY, page=2,
                                   section_title="Diagnosis", title="01-knee-consultation.pdf")
    return RetrievedChunk.model_validate({**base, **changes})


def test_a_chunk_belongs_to_a_note_or_to_a_document_never_both_never_neither() -> None:
    assert note_chunk().document_id is None and pdf_chunk().note_id is None
    with pytest.raises(ValidationError):
        note_chunk(document_id=3)
    with pytest.raises(ValidationError):
        pdf_chunk(note_id=7, start=0, end=5)
    with pytest.raises(ValidationError):
        RetrievedChunk(chunk_id=1, position=0, text="x", score=0.5, body_part=None, severity=None, note_date=None)


def test_a_note_citation_needs_its_offsets_and_a_pdf_citation_needs_its_page_and_has_none() -> None:
    Citation(note_id=7, chunk_id=1, start=0, end=5, quote="Knee")
    Citation(document_id=3, chunk_id=2, page=2, quote="Suspected")
    for bad in (
        dict(note_id=7, chunk_id=1, quote="x"),  # no offsets
        dict(document_id=3, chunk_id=2, quote="x"),  # no page
        dict(document_id=3, chunk_id=2, quote="x", page=2, start=0, end=5),  # a PDF has no offsets
        dict(note_id=7, document_id=3, chunk_id=2, quote="x", start=0, end=5, page=2),  # both
        dict(chunk_id=2, quote="x"),  # neither
    ):
        with pytest.raises(ValidationError):
            Citation.model_validate(bad)


def test_a_note_citation_is_written_out_exactly_as_before_and_a_pdf_citation_has_its_own_keys() -> None:
    note = Citation(note_id=7, chunk_id=1, start=0, end=5, quote="Knee", note_date=DAY)
    assert note.model_dump(mode="json") == {"note_id": 7, "chunk_id": 1, "start": 0, "end": 5, "quote": "Knee", "note_date": "2024-03-12"}
    pdf = Citation(document_id=3, chunk_id=2, page=2, quote="Suspected", section_title="Diagnosis", title="01.pdf", doc_date=DAY)
    assert pdf.model_dump(mode="json") == {
        "document_id": 3, "chunk_id": 2, "quote": "Suspected", "page": 2, "section_title": "Diagnosis", "title": "01.pdf", "doc_date": "2024-03-12",
    }


def test_a_note_passage_keeps_its_label_and_a_pdf_passage_says_its_document_page_and_section() -> None:
    assert passage_label(note_chunk()) == "dated 2026-03-03 (March 3, 2026)"
    assert passage_label(pdf_chunk()) == 'document "01-knee-consultation.pdf", dated 2024-03-12 (March 12, 2024), page 2, section "Diagnosis"'
    assert passage_label(pdf_chunk(section_title=None)).endswith("page 2")


def test_the_prompt_numbers_notes_and_pdf_passages_in_the_same_list() -> None:
    user = build_messages("knee?", [note_chunk(), pdf_chunk()])[1]["content"]
    assert "[1] (dated 2026-03-03 (March 3, 2026)) Knee pain after running." in user
    assert '[2] (document "01-knee-consultation.pdf", dated 2024-03-12 (March 12, 2024), page 2, section "Diagnosis") Suspected' in user


def test_a_pdf_quote_is_checked_word_for_word_against_the_saved_chunk_text() -> None:
    chunks = [pdf_chunk()]
    assert find_bad_quotes([Quote(chunkId=1, text="Suspected medial meniscus strain")], chunks) == []
    wrong = Quote(chunkId=1, text="Suspected lateral meniscus strain")
    assert find_bad_quotes([wrong], chunks) == [wrong]
    header_only = Quote(chunkId=1, text="01-knee-consultation.pdf")  # the title is a label, not part of the text
    assert find_bad_quotes([header_only], chunks) == [header_only]


def test_a_pdf_chunk_becomes_a_pdf_citation_with_its_page_and_a_note_chunk_is_unchanged() -> None:
    chunks = [note_chunk(), pdf_chunk()]
    note, pdf = make_citations([Quote(chunkId=1, text="pain after"), Quote(chunkId=2, text="Suspected medial")], chunks)
    assert (note.note_id, note.start, note.end, note.document_id) == (7, 10 + 5, 10 + 5 + len("pain after"), None)
    assert (pdf.document_id, pdf.chunk_id, pdf.page, pdf.section_title, pdf.title, pdf.doc_date) == (3, 2, 2, "Diagnosis", "01-knee-consultation.pdf", DAY)
    assert pdf.note_id is None and pdf.start is None and pdf.quote == "Suspected medial"


def test_the_memory_keeps_notes_as_before_and_names_a_document_by_its_own_id() -> None:
    notes = [Citation(note_id=7, chunk_id=1, start=0, end=5, quote="Knee", note_date=DAY)]
    assert with_sources("ok", notes) == "ok\n(Sources: note 7 dated 2024-03-12.)"
    both = [*notes, Citation(document_id=3, chunk_id=2, page=2, quote="Suspected", doc_date=DAY),
            Citation(document_id=4, chunk_id=5, page=1, quote="No date", doc_date=None)]
    assert with_sources("ok", both) == "ok\n(Sources: note 7 dated 2024-03-12, document 3 dated 2024-03-12, document 4 dated no date.)"


def test_a_repeated_quote_is_kept_once_but_two_quotes_of_one_pdf_chunk_are_two() -> None:
    a = Citation(document_id=3, chunk_id=2, page=2, quote="Suspected medial")
    b = Citation(document_id=3, chunk_id=2, page=2, quote="strain of the left knee")
    note = Citation(note_id=7, chunk_id=1, start=0, end=5, quote="Knee")
    assert unique([a, a, b, note, note]) == [a, b, note]


def test_the_same_words_on_two_pages_of_one_document_are_two_citations() -> None:
    page_two = Citation(document_id=3, chunk_id=2, page=2, quote="Return in four weeks")
    page_five = Citation(document_id=3, chunk_id=9, page=5, quote="Return in four weeks")
    assert unique([page_two, page_five, page_two]) == [page_two, page_five]


def test_the_agents_quote_lines_name_a_pdf_by_its_document_page_and_date() -> None:
    note = Citation(note_id=7, chunk_id=1, start=0, end=5, quote="Knee", note_date=DAY)
    pdf = Citation(document_id=3, chunk_id=2, page=2, quote="Suspected", doc_date=DAY)
    assert quote_lines([note, pdf]) == '- "Knee" (note 7, dated 2024-03-12)\n- "Suspected" (document 3, page 2, dated 2024-03-12)'


def test_a_pdf_quote_that_differs_only_by_a_line_break_passes_and_an_invented_one_is_retried_once_then_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.ask_notes.answer import REFUSAL, answer_from_chunks

    chunks = [pdf_chunk(text="Suspected medial meniscus\nstrain of the  left knee.")]
    good = '{"found": true, "quotes": [{"chunkId": 1, "text": "medial meniscus strain of the left knee"}], "answer": "A meniscus strain."}'
    bad = '{"found": true, "quotes": [{"chunkId": 1, "text": "a torn ACL of the left knee"}], "answer": "A torn ACL."}'
    replies = [good]
    monkeypatch.setattr("app.ask_notes.answer.chat", lambda messages, model=None: replies.pop(0))
    passed = answer_from_chunks("What is the diagnosis?", chunks)
    assert not passed.refused and passed.citations[0].page == 2 and passed.citations[0].document_id == 3
    calls: list[int] = []
    replies = [bad, bad]

    def counted_chat(messages: list[dict[str, str]], model: str | None = None) -> str:
        calls.append(1)
        return replies.pop(0)

    monkeypatch.setattr("app.ask_notes.answer.chat", counted_chat)
    refused = answer_from_chunks("What is the diagnosis?", chunks)
    assert (refused.refused, refused.answer, refused.citations, len(calls)) == (True, REFUSAL, [], 2)
