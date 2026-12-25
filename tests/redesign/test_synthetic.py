import json
import re
from datetime import date, datetime
from pathlib import Path

import pytest

from app.ask_notes.ingest import content_hash
from app.redesign import synthetic
from app.redesign.synthetic import (
    NOTES_DIR,
    SYNTHETIC_USER,
    TRUTH_USER,
    Saved,
    SyntheticNote,
    compare,
    extractable,
    load_batches,
    same_body_part,
    split_side,
)
from app.semantic_search.extraction.schema import Injury
from tests.redesign.test_measure_data import FakeConn

HEADER = re.compile(r"^([A-Z][a-z]+ \d{1,2}, \d{4})\n")


@pytest.fixture(scope="module")
def notes() -> list[SyntheticNote]:
    return load_batches()


def test_every_batch_has_20_notes() -> None:
    for path in sorted(NOTES_DIR.glob("batch_*.json")):
        assert len(json.loads(path.read_text(encoding="utf-8"))) == 20, path.name


def test_ids_are_unique_and_dates_go_forward(notes: list[SyntheticNote]) -> None:
    assert len({n.id for n in notes}) == len(notes)
    dates = [n.truth.date for n in notes]
    assert dates == sorted(dates)


def test_a_date_line_matches_the_truth(notes: list[SyntheticNote]) -> None:
    for n in notes:
        header = HEADER.match(n.text)
        if header:
            assert datetime.strptime(header.group(1), "%B %d, %Y").date() == n.truth.date, n.id  # noqa: DTZ007


def test_a_pain_level_in_the_truth_is_written_in_the_text(notes: list[SyntheticNote]) -> None:
    for n in notes:
        if n.truth.severity is not None:
            assert f"{n.truth.severity} out of 10" in n.text, n.id


def test_a_note_where_nothing_hurts_has_no_body_part(notes: list[SyntheticNote]) -> None:
    for n in notes:
        if n.truth.body_part is None:
            assert n.truth.severity is None and n.truth.injury is None, n.id


def test_save_all_uses_the_synthetic_user(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    saved: list[tuple[str, str]] = []

    class Result:
        note_id, chunks, created = 1, 2, True

    def fake_ingest(text: str, model: str, user_id: str) -> Result:
        saved.append((text, user_id))
        return Result()

    monkeypatch.setattr(synthetic, "setup_db", lambda: None)
    monkeypatch.setattr(synthetic, "ingest_note", fake_ingest)
    monkeypatch.setenv("EMBED_MODEL", "fake")
    note = SyntheticNote.model_validate(
        {"id": "x1", "text": "June 1, 2021\n\nKnee 2 out of 10.",
         "truth": {"date": "2021-06-01", "body_part": "knee", "injury": "sprain", "severity": 2}})
    synthetic.save_all([note])
    assert saved == [("June 1, 2021\n\nKnee 2 out of 10.", SYNTHETIC_USER)]


def test_truth_body_parts_are_written_out(notes: list[SyntheticNote]) -> None:
    for n in notes:
        part = n.truth.body_part
        if part is not None:
            assert part == part.lower(), n.id
            assert split_side(part)[1] and not set(part.split()) & {"l", "r"}, n.id


@pytest.mark.parametrize(
    ("saved", "truth", "same"),
    [
        ("Right Knee", "right knee", True),
        ("R. knee", "right knee", True),
        ("knee", "right knee", False),  # the side is missing
        ("left knee", "right knee", False),
        ("Achilles tendon", "left achilles", False),
        ("left Achilles tendon", "left achilles", True),
        ("heel", "neck", False),
        (None, None, True),
        ("knee", None, False),
        (None, "neck", False),
        ("Neck", "neck", True),
    ],
)
def test_same_body_part(saved: str | None, truth: str | None, same: bool) -> None:
    assert same_body_part(saved, truth) is same


A_TEXT = "January 4, 2021\n\nLeft knee 3 out of 10."
B_TEXT = "February 1, 2021\n\nNeck stiff."


def make(id: str, text: str, day: str, part: str | None, severity: int | None) -> SyntheticNote:
    return SyntheticNote.model_validate(
        {"id": id, "text": text, "truth": {"date": day, "body_part": part, "injury": "x", "severity": severity}})


def test_compare_counts_right_and_lists_wrong() -> None:
    good = make("a", A_TEXT, "2021-01-04", "left knee", 3)
    bad = make("b", B_TEXT, "2021-02-01", "neck", None)
    unsaved = make("c", "C", "2021-03-01", None, None)
    saved = {
        content_hash(A_TEXT): Saved(note_date=date(2021, 1, 4), body_part="Left Knee", severity=3),
        content_hash(B_TEXT): Saved(note_date=date(2023, 2, 1), body_part="neck", severity=2),
    }
    lines = compare([good, bad, unsaved], saved)
    assert lines[0] == "Extraction against the truth (2 notes saved, 1 not saved yet):"
    assert "  date: 1 of 2 right" in lines
    assert "  pain level: 1 of 2 right" in lines
    assert "  body part: 2 of 2 right" in lines
    assert "  b date: saved 2023-02-01, expected 2021-02-01" in lines
    assert "  b pain level: saved 2, expected None" in lines


@pytest.mark.parametrize(
    ("text", "part", "expected"),
    [
        ("March 10, 2021\n\nWrist is a 1 out of 10.", "right wrist", (date(2021, 3, 10), "wrist")),
        ("March 10, 2021\n\nR wrist is a 1 out of 10.", "right wrist", (date(2021, 3, 10), "right wrist")),
        ("26/01/2022\n\nLeft knee a 3 out of 10.", "left knee", (date(2021, 3, 10), "left knee")),
        ("Feb 20th 2022\n\nKnee a 2 out of 10.", "left knee", (date(2021, 3, 10), "knee")),
        ("Tuesday evening. Achilles about the same.", "left achilles", (None, "achilles")),
        ("Saturday. My right hip is tight.", "right hip flexor", (None, "right hip flexor")),
    ],
)
def test_extractable_keeps_only_what_the_note_says(
    text: str, part: str, expected: tuple[date | None, str | None]
) -> None:
    note = make("x", text, "2021-03-10", part, None)
    assert extractable(note) == expected


def test_an_undated_note_expects_no_date() -> None:
    text = "Tuesday evening. Achilles about the same."
    note = make("u", text, "2021-01-19", "left achilles", None)
    lines = compare([note], {content_hash(text): Saved(note_date=None, body_part="Achilles", severity=None)})
    assert "  date: 1 of 1 right" in lines
    assert "  body part: 1 of 1 right" in lines


def test_load_saved_and_delete_all_touch_only_the_synthetic_users(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = FakeConn([("h1", date(2021, 1, 4), "knee", 3)], [(1,), (2,)])
    monkeypatch.setattr(synthetic, "connect", lambda with_vectors=True: conn)
    saved = synthetic.load_saved()
    assert saved == {"h1": Saved(note_date=date(2021, 1, 4), body_part="knee", severity=3)}
    assert synthetic.delete_all() == 2
    assert [params for _, params in conn.calls] == [(SYNTHETIC_USER,), ([SYNTHETIC_USER, TRUTH_USER],)]
    assert "user_id = %s" in conn.calls[0][0]
    assert "user_id = ANY(%s)" in conn.calls[1][0]


@pytest.mark.parametrize(
    ("argv", "branch"), [([], "save"), (["--check"], "check"), (["--delete"], "delete"), (["--truth"], "truth")]
)
def test_main_runs_one_branch(
    eval_database: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], argv: list[str], branch: str
) -> None:
    ran: list[str] = []
    note = make("x", A_TEXT, "2021-01-04", "left knee", 3)
    monkeypatch.setattr(synthetic, "load_batches", lambda: [note])
    monkeypatch.setattr(synthetic, "save_all", lambda notes: ran.append("save"))
    monkeypatch.setattr(synthetic, "save_truth", lambda notes: ran.append("truth"))

    def fake_load_saved(user_id: str = "synthetic") -> dict[str, Saved]:
        ran.append("check")
        return {}

    def fake_delete_all() -> int:
        ran.append("delete")
        return 0

    monkeypatch.setattr(synthetic, "load_saved", fake_load_saved)
    monkeypatch.setattr(synthetic, "delete_all", fake_delete_all)
    monkeypatch.setattr("sys.argv", ["synthetic", *argv])
    synthetic.main()
    assert ran == [branch]
    out = capsys.readouterr().out
    if branch == "delete":
        assert "Deleted 0 synthetic notes." in out
    if branch == "check":
        assert "1 not saved yet" in out


def test_save_truth_writes_the_true_fields_under_its_own_user(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = FakeConn()
    monkeypatch.setattr(synthetic, "setup_db", lambda: None)
    monkeypatch.setattr(synthetic, "connect", lambda with_vectors=True: conn)
    synthetic.save_truth([make("a", A_TEXT, "2021-01-04", "left knee", 3)])
    (query, params), = conn.calls
    assert "INSERT INTO notes" in query
    assert params == {
        "user_id": TRUTH_USER, "hash": content_hash(A_TEXT), "text": A_TEXT, "injury": "x",
        "body_part": "left knee", "severity": 3, "date": date(2021, 1, 4),
    }


def test_check_reads_the_user_it_is_given(eval_database: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """The golden set's notes belong to golden: --check --user golden compares those."""
    users: list[str] = []

    def fake_load_saved(user_id: str = "synthetic") -> dict[str, Saved]:
        users.append(user_id)
        return {}

    monkeypatch.setattr(synthetic, "load_saved", fake_load_saved)
    monkeypatch.setattr("sys.argv", ["synthetic", "--check", "--user", "golden"])
    synthetic.main()
    monkeypatch.setattr("sys.argv", ["synthetic", "--check"])
    synthetic.main()
    assert users == ["golden", "synthetic"]


def test_reread_compares_what_saving_would_store(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    note = SyntheticNote(id="n1", text="March 3, 2022\nLeft knee sore, 4 out of 10.",
                         truth=synthetic.Truth(date=date(2022, 3, 3), body_part="left knee", injury="sore", severity=4))
    wrong_model = Injury(injury="sore", body_part="elbow", severity=9, cause=None, date=None)
    monkeypatch.setattr("app.ask_notes.ingest.extract", lambda text: wrong_model)

    lines = compare([note], synthetic.reread([note]))

    assert "n1: date 2022-03-03, body part left knee, pain level 4" in capsys.readouterr().out
    assert lines[1:] == ["  date: 1 of 1 right", "  pain level: 1 of 1 right", "  body part: 1 of 1 right"]


def test_reread_refuses_fewer_than_one_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["synthetic", "--reread", "--runs", "0"])

    with pytest.raises(SystemExit):
        synthetic.main()
