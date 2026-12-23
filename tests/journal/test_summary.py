"""The doctor summary, layer 1: plain code and plain SQL, no model. Fake notes and PDFs, safe to print."""

import os
import uuid
from collections.abc import Iterator
from datetime import date

import pytest

from app.ask_notes.setup_db import setup_db
from app.core.db import connect
from app.journal.summary import body_part_key, injury, pain_change, summary


def test_left_and_right_are_taken_off_the_body_part() -> None:
    assert body_part_key("Right knee") == ("knee", "right")
    assert body_part_key("KNEE") == ("knee", None)
    assert body_part_key("  left   achilles ") == ("achilles", "left")
    assert body_part_key("lower back") == ("lower back", None)


def test_no_body_part_or_only_a_side_is_no_body_part() -> None:
    assert body_part_key(None) == (None, None)
    assert body_part_key("") == (None, None)
    assert body_part_key("left") == (None, "left")


def test_pain_change_needs_two_levels() -> None:
    assert pain_change([]) is None
    assert pain_change([(date(2026, 3, 2), 7)]) is None


def test_pain_change_says_lower_higher_or_about_the_same_with_its_numbers() -> None:
    lower = pain_change([(date(2026, 3, 2), 7), (date(2026, 3, 20), 5), (date(2026, 4, 10), 3)])
    assert lower is not None and lower.trend == "lower"
    assert lower.text == "Pain 7 on Mar 2, 2026, 3 on Apr 10, 2026 (lower than at first)."
    higher = pain_change([(date(2026, 3, 2), 2), (date(2026, 4, 10), 6)])
    assert higher is not None and higher.trend == "higher"
    same = pain_change([(date(2026, 3, 2), 5), (date(2026, 4, 10), 6)])
    assert same is not None and same.trend == "about_the_same" and "about the same as at first" in same.text


def test_an_injury_with_no_data_at_all_is_all_none() -> None:
    result = injury("knee", [], [])
    assert (result.first_date, result.last_date, result.highest_severity, result.latest_severity, result.pain_change) == (None,) * 5
    assert result.note_count == 0


# These need a real Postgres (docker compose up -d). Without DATABASE_URL they are skipped.
needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (use --env-file .env.test, see README.md)")

# (body part, severity, date, cause)
NOTES = [
    ("Right knee", 7, date(2026, 3, 2), "downhill run"),
    ("knee", 5, date(2026, 3, 20), None),
    ("Knee", 3, date(2026, 4, 10), None),
    ("lower back", 4, date(2026, 3, 9), "lifting"),
    ("ankle", 6, None, None),  # no date
    (None, 2, date(2026, 2, 1), None),  # no body part
]


def add_note(conn, user_id: str, body_part, severity, note_date, cause) -> None:  # type: ignore[no-untyped-def]
    conn.execute(
        "INSERT INTO notes (user_id, content_hash, text, body_part, severity, note_date, cause) VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (user_id, str(uuid.uuid4()), "fake note text", body_part, severity, note_date, cause),
    )


def add_document(conn, user_id: str, body_part, doc_date, diagnosis) -> None:  # type: ignore[no-untyped-def]
    conn.execute(
        "INSERT INTO documents (user_id, file_hash, file_path, original_name, page_count, doc_date, body_part, diagnosis)"
        " VALUES (%s, %s, 'x.pdf', 'knee-report.pdf', 1, %s, %s, %s)",
        (user_id, str(uuid.uuid4()), doc_date, body_part, diagnosis),
    )


@pytest.fixture
def user() -> Iterator[str]:
    setup_db()
    user_id = f"test-{uuid.uuid4()}"
    other = f"test-{uuid.uuid4()}"
    with connect() as conn:
        for row in NOTES:
            add_note(conn, user_id, *row)
        add_document(conn, user_id, "left knee", date(2026, 3, 12), "suspected meniscus strain")
        add_document(conn, user_id, None, None, None)
        add_note(conn, other, "knee", 9, date(2026, 3, 3), "someone else")  # another user: never shown
        add_document(conn, other, "knee", date(2026, 3, 3), "someone else's diagnosis")
    yield user_id
    with connect() as conn:
        conn.execute("DELETE FROM notes WHERE user_id IN (%s, %s)", (user_id, other))
        conn.execute("DELETE FROM documents WHERE user_id IN (%s, %s)", (user_id, other))


@needs_db
def test_three_spellings_of_knee_are_one_injury_with_the_numbers(user: str) -> None:
    knee = next(i for i in summary(user).injuries if i.body_part == "knee")
    assert [n.severity for n in knee.notes] == [7, 5, 3]
    assert [n.side for n in knee.notes] == ["right", None, None]
    assert (knee.first_date, knee.last_date) == (date(2026, 3, 2), date(2026, 4, 10))
    assert (knee.note_count, knee.highest_severity, knee.latest_severity) == (3, 7, 3)
    assert knee.pain_change is not None and knee.pain_change.trend == "lower"
    assert [(d.diagnosis, d.side) for d in knee.documents] == [("suspected meniscus strain", "left")]


@needs_db
def test_order_is_latest_activity_first_and_no_body_part_last(user: str) -> None:
    assert [i.body_part for i in summary(user).injuries] == ["knee", "lower back", "ankle", None]


@needs_db
def test_a_note_without_a_date_is_listed_last_and_keeps_its_level_but_not_the_trend(user: str) -> None:
    ankle = next(i for i in summary(user).injuries if i.body_part == "ankle")
    assert [n.note_date for n in ankle.notes] == [None]
    assert (ankle.highest_severity, ankle.latest_severity, ankle.pain_change, ankle.first_date) == (6, None, None, None)


@needs_db
def test_a_document_with_nothing_saved_shows_none_everywhere(user: str) -> None:
    unnamed = next(i for i in summary(user).injuries if i.body_part is None)
    document = unnamed.documents[0]
    assert (document.doc_date, document.doctor, document.diagnosis, document.medications, document.follow_ups) == (None,) * 5
    assert document.title == "knee-report.pdf"


@needs_db
def test_the_date_range_filters_notes_and_documents_and_leaves_out_undated(user: str) -> None:
    result = summary(user, date(2026, 3, 1), date(2026, 3, 31))
    knee = next(i for i in result.injuries if i.body_part == "knee")
    assert [n.severity for n in knee.notes] == [7, 5] and len(knee.documents) == 1
    assert "ankle" not in [i.body_part for i in result.injuries]
    assert summary(user, date(2027, 1, 1), None).injuries == []


@needs_db
def test_another_users_notes_and_documents_never_appear(user: str) -> None:
    everything = summary(user)
    assert 9 not in [n.severity for i in everything.injuries for n in i.notes]
    assert "someone else's diagnosis" not in [d.diagnosis for i in everything.injuries for d in i.documents]
    assert sum(i.note_count for i in everything.injuries) == len(NOTES)


@needs_db
def test_an_empty_journal_is_an_empty_list() -> None:
    setup_db()
    assert summary(f"test-{uuid.uuid4()}").injuries == []
