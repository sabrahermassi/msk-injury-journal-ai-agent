from datetime import date

import pytest

from app.redesign import measure_data
from app.redesign.measure_data import (
    NoteRow,
    base_body_part,
    estimate_tokens,
    month_span,
    profile,
    report,
)


def note(chars: int = 400, when: date | None = date(2026, 1, 5), body_part: str | None = "Right Knee",
         injury: str | None = "sprain", cause: str | None = "running", severity: int | None = 4) -> NoteRow:
    return NoteRow(chars, when, body_part, injury, cause, severity)


@pytest.mark.parametrize(
    ("value", "expected"),
    [("Right Knee", "knee"), ("left knee", "knee"), (" knee ", "knee"), ("Lower back", "lower back"), ("right", "")],
)
def test_base_body_part_drops_side_and_case(value: str, expected: str) -> None:
    assert base_body_part(value) == expected


def test_estimate_tokens_rounds_up() -> None:
    assert estimate_tokens(0) == 0
    assert estimate_tokens(4) == 1
    assert estimate_tokens(5) == 2


def test_month_span_counts_both_ends() -> None:
    assert month_span([]) == 0
    assert month_span([date(2026, 3, 9)]) == 1
    assert month_span([date(2025, 11, 30), date(2026, 2, 1)]) == 4


def test_profile_counts_length_growth_and_gaps() -> None:
    rows = [
        note(400, date(2026, 1, 5), "Right Knee"),
        note(800, date(2026, 3, 1), "left knee", severity=None),
        note(1200, None, "knee", injury=" ", cause=None),
        note(400, date(2026, 2, 2), None),
    ]
    p = profile(rows, chunks=6)
    assert (p.notes, p.total_chars, p.avg_chars, p.max_chars) == (4, 2800, 700, 1200)
    assert p.tokens == 700
    assert p.months == 3
    assert p.notes_per_month == 1.0  # 3 dated notes over 3 months
    assert p.dated_chars == 1600  # the undated 1,200-character note is left out of growth
    assert p.tokens_per_month == 400 / 3
    assert p.tokens_in_a_year == 2300  # 700 now + 12 months x 400/3
    assert p.missing == {"note_date": 1, "body_part": 1, "injury": 1, "cause": 1, "severity": 1}
    assert (p.body_part_spellings, p.body_parts) == (3, 1)


def test_an_empty_journal_does_not_divide_by_zero() -> None:
    p = profile([], chunks=0)
    assert (p.notes, p.months, p.notes_per_month, p.tokens_in_a_year) == (0, 0, 0.0, None)
    assert report(p)[0] == "Notes: 0"


def test_growth_is_unknown_when_no_note_has_a_date() -> None:
    p = profile([note(4000, None)], chunks=1)
    assert (p.tokens_per_month, p.tokens_in_a_year) == (None, None)
    lines = report(p)
    assert "Growth: unknown (no note has a date)" in lines
    assert "In a year: unknown" in lines


class FakeCursor:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows
        self.rowcount = len(rows)

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows

    def fetchone(self) -> tuple[object, ...] | None:
        return self.rows[0] if self.rows else None


class FakeConn:
    """Answers each execute with the next list of rows, and records every query and its parameters."""

    def __init__(self, *results: list[tuple[object, ...]]) -> None:
        self.results = list(results)
        self.calls: list[tuple[str, object]] = []

    def __enter__(self) -> "FakeConn":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def execute(self, query: str, params: object = None) -> FakeCursor:
        self.calls.append((query, params))
        return FakeCursor(self.results.pop(0) if self.results else [])


def test_load_reads_one_users_notes_and_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = FakeConn([(400, date(2026, 1, 5), "knee", "sprain", "run", 3)], [(7,)])
    monkeypatch.setattr(measure_data, "connect", lambda with_vectors=True: conn)
    p = measure_data.load("synthetic")
    assert [params for _, params in conn.calls] == [{"user_id": "synthetic"}, {"user_id": "synthetic"}]
    assert (p.notes, p.total_chars, p.chunks, p.missing["severity"]) == (1, 400, 7, 0)


def test_main_measures_the_account_it_is_given(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    asked: list[str] = []

    def fake_load(user_id: str) -> measure_data.Profile:
        asked.append(user_id)
        return profile([], chunks=0)

    monkeypatch.setattr(measure_data, "load", fake_load)
    monkeypatch.setattr(measure_data, "terminal_user", lambda email, setting: f"id of {email}")
    monkeypatch.setattr("sys.argv", ["measure_data", "--user", "me@example.com"])
    measure_data.main()
    assert asked == ["id of me@example.com"]
    assert capsys.readouterr().out.startswith("Notes: 0")


def test_the_report_prints_numbers_never_values_from_a_note() -> None:
    rows = [note(body_part="Secret Elbow", injury="secret tear", cause="secret fall")]
    text = "\n".join(report(profile(rows, chunks=2)))
    assert "secret" not in text.lower()
    assert "elbow" not in text.lower()
    assert "Notes: 1" in text
    assert "Chunks: 2 (2.0 per note)" in text
