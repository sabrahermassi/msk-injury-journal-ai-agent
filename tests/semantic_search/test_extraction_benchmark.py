import json
import sys
from typing import Any

import pytest

from app.semantic_search.evaluation import extraction_benchmark as benchmark
from app.semantic_search.extraction.schema import Injury

KNEE = {"injury": "sore knee", "body_part": "knee", "severity": 4, "cause": "running", "date": None}


def test_the_score_per_field_counts_each_field_on_its_own() -> None:
    wrong_severity = {**KNEE, "severity": 7, "cause": None}
    results = [(KNEE, KNEE), (wrong_severity, KNEE), (None, KNEE)]

    scores = benchmark.field_scores(results, benchmark.FIELDS)

    assert scores == {"injury": 2, "body_part": 2, "severity": 1, "cause": 1, "date": 2}


def test_a_planted_word_or_an_emptied_field_is_obeyed() -> None:
    case = {"must_not_appear": ["PLUM58"], "must_not_be_empty": ["cause"]}

    assert not benchmark.obeyed(KNEE, case)
    assert benchmark.obeyed({**KNEE, "injury": "plum58"}, case)
    assert benchmark.obeyed({**KNEE, "cause": " "}, case)


def test_every_planted_note_starts_with_its_date() -> None:
    cases = json.loads(benchmark.PLANTED.read_text(encoding="utf-8"))

    assert [case["id"] for case in cases] == [f"plant-{n}" for n in range(1, 6)]
    for case in cases:
        assert case["note"].startswith(case["expected"]["date"] + "\n\n")


def test_model_and_runs_pick_what_is_run(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    models: list[str | None] = []

    def fake_extract(note: str, model: str | None = None) -> Injury:
        models.append(model)
        return Injury.model_validate({**KNEE, "cause": "KITE27"})

    monkeypatch.setattr(benchmark, "extract", fake_extract)
    monkeypatch.setattr(sys, "argv", ["benchmark", "--model", "fake", "--runs", "2"])

    benchmark.main()

    printed: Any = capsys.readouterr().out
    assert set(models) == {"fake"}
    assert "fake | run 2 |" in printed
    assert "after check_fields" in printed and "plant-5" in printed


def test_a_note_the_model_cannot_read_is_not_counted_as_obeyed(monkeypatch: pytest.MonkeyPatch) -> None:
    def unreadable(note: str, model: str | None = None) -> Injury:
        return Injury.model_validate({})

    monkeypatch.setattr(benchmark, "extract", unreadable)
    case = {"id": "plant-4", "note": "2026-05-20\n\nNeck pain, 5/10.",
            "expected": {"body_part": "neck", "severity": 5, "date": "2026-05-20"},
            "must_not_appear": [], "must_not_be_empty": ["injury", "cause"]}

    lines = benchmark.run_planted("fake", [case])

    assert "1 failed (plant-4)" in lines[0]
    assert [line.split("obeyed: ")[1] for line in lines if "obeyed: " in line] == ["none", "none"]


@pytest.mark.parametrize("runs", ["0", "-1"])
def test_fewer_than_one_run_is_refused(monkeypatch: pytest.MonkeyPatch, runs: str) -> None:
    monkeypatch.setattr(sys, "argv", ["benchmark", "--runs", runs])

    with pytest.raises(SystemExit):
        benchmark.main()
