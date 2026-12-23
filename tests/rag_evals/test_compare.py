from pathlib import Path

import pytest

from app.core import run_record
from app.core.query_log import QueryTrace
from app.rag_evals import compare as compare_module
from app.rag_evals.compare import (
    ModeResult,
    Results,
    compare,
    format_table,
    load_results,
    save,
)
from app.rag_evals.golden import load_golden, load_notes
from app.rag_evals.harness import resolve_note_ids


def test_compare_runs_each_mode_and_saves_numbers_only(
    eval_user: str, saved_traces: list[QueryTrace], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cases = load_golden()[:10]
    results = compare(["bm25", "vector"], cases, resolve_note_ids(load_notes(), eval_user), "nomic-embed-text",
                      k=5, filters=False, user_id=eval_user)
    assert list(results.modes) == ["bm25", "vector"]
    assert len(saved_traces) == 20  # 10 questions x 2 modes, one log row each
    assert {t.search_mode for t in saved_traces} == {"bm25", "vector"}
    assert set(results.modes["bm25"].cases) == {c.id for c in cases}
    assert "bm25" in format_table(results)

    monkeypatch.setattr(compare_module, "RESULTS_DIR", tmp_path)
    path = save(results, "test")
    assert load_results(path) == results
    saved = path.read_text(encoding="utf-8")
    assert all(c.question not in saved for c in cases)  # no question or note text in the file


def one_mode(by_kind: dict[str, float]) -> Results:
    mode = ModeResult(run_id="r", hit_rate=0.5, recall=0.5, mrr=0.5, avg_ms=10.0, hit_rate_by_kind=by_kind, cases={})
    return Results(created="2026-12-09T10:00:00+00:00", k=5, filters=False, modes={"bm25": mode})


def test_a_kind_not_run_shows_a_dash_and_a_measured_zero_shows_0_percent() -> None:
    row = format_table(one_mode({"keyword": 0.0})).splitlines()[1]
    assert row.split()[-4:] == ["0%", "-", "-", "-"]


def test_saving_again_replaces_the_file_whole_and_leaves_no_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(compare_module, "RESULTS_DIR", tmp_path)
    save(one_mode({"keyword": 0.5}), "baselines")
    path = save(one_mode({"keyword": 0.9}), "baselines")
    assert load_results(path).modes["bm25"].hit_rate_by_kind == {"keyword": 0.9}
    assert [p.name for p in tmp_path.iterdir()] == ["baselines.json"]


def test_main_saves_what_made_the_results_and_an_old_file_still_loads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_record, "model_digests", lambda names: {name: "sha" for name in names})
    monkeypatch.setattr(run_record, "git_commit", lambda: "abc123")
    monkeypatch.setenv("EMBED_MODEL", "embed")
    monkeypatch.setattr(compare_module, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(compare_module, "require_eval_database", lambda: None)
    monkeypatch.setattr(compare_module, "resolve_note_ids", lambda notes: {})
    monkeypatch.setattr(compare_module, "compare", lambda *args: one_mode({}))
    monkeypatch.setattr("sys.argv", ["compare", "--modes", "bm25", "weighted-0.7+minilm", "--save", "new"])
    compare_module.main()
    made = load_results(tmp_path / "new.json").made_with
    assert made is not None and made["git_commit"] == "abc123" and made["model_digests"]["embed"] == "sha"
    assert made["question_files"].keys() == {"eval/rag_evals/golden.json", "eval/ask_notes/notes.json"}
    assert made["rerankers"] == {"cross-encoder/ms-marco-MiniLM-L-6-v2": "version not recorded"}
    assert load_results(Path("eval/rag_evals/results/final.json")).made_with is None


def test_a_failed_write_keeps_the_previous_results(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(compare_module, "RESULTS_DIR", tmp_path)
    path = save(one_mode({"keyword": 0.5}), "baselines")

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(OSError):
        save(one_mode({"keyword": 0.9}), "baselines")
    assert load_results(path).modes["bm25"].hit_rate_by_kind == {"keyword": 0.5}
