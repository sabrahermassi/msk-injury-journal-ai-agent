"""The eval questions, their expected answers and the targets are fixed: a better score must come from a better agent.

tests/fixed_evals.sha256 holds a hash of every fixed file (same format as shasum). Any change fails here, so it shows in
the pull request and the owner sees it. It can't stop someone from changing the hash too.
"""

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from app.agent import golden_report

ROOT = Path(__file__).parents[1]
HASHES = ROOT / "tests" / "fixed_evals.sha256"
TARGETS_LINE = "app/agent/golden_report.py:TARGETS+COST_LIMITS"
NOT_FIXED = {".gitkeep", ".DS_Store", "make_pdfs.py"}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def hashes_now(root: Path) -> dict[str, str]:
    """Every file in eval/ outside results/, the case files kept next to the agent's code, and the targets."""
    files = [p for p in (root / "eval").rglob("*") if p.is_file() and p.name not in NOT_FIXED
             and not {"results", "__pycache__"} & set(p.relative_to(root).parts)]
    files += (root / "app").rglob("*_cases.json")
    targets = json.dumps([golden_report.TARGETS, golden_report.COST_LIMITS])
    return {p.relative_to(root).as_posix(): sha(p.read_bytes()) for p in files} | {TARGETS_LINE: sha(targets.encode())}


def saved_hashes() -> dict[str, str]:
    lines = HASHES.read_text(encoding="utf-8").splitlines()
    return {name: digest for digest, name in (line.split("  ", 1) for line in lines)}


def changes(root: Path) -> list[str]:
    saved, now = saved_hashes(), hashes_now(root)
    return ([f"deleted: {name}" for name in sorted(saved.keys() - now.keys())]
            + [f"new: {now[name]}  {name}" for name in sorted(now.keys() - saved.keys())]
            + [f"changed: {now[name]}  {name}" for name in sorted(saved.keys() & now.keys()) if saved[name] != now[name]])


def test_no_question_expected_answer_or_target_changed() -> None:
    found = changes(ROOT)
    assert not found, (
        "Fixed eval files or targets changed:\n  " + "\n  ".join(found)
        + "\nThis needs the owner's OK. With it, put the new hash in tests/fixed_evals.sha256 in the same pull request."
        " Without it, undo the change."
    )


# ---------- the lock itself, on a copy ----------

@pytest.fixture
def copy(tmp_path: Path) -> Path:
    for name in saved_hashes().keys() - {TARGETS_LINE}:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, tmp_path / name)
    assert changes(tmp_path) == []
    return tmp_path


@pytest.mark.parametrize("name", ["eval/ask_notes/answers.json", "eval/redesign/documents/01-knee-consultation.pdf",
                                  "app/agent/injection_cases.json"])
def test_a_changed_file_is_named(copy: Path, name: str) -> None:
    with (copy / name).open("ab") as file:
        file.write(b" ")
    [found] = changes(copy)
    assert found.startswith("changed: ") and found.endswith(f"  {name}")


@pytest.mark.parametrize("name", ["eval/agent/golden_v2.json", "eval/new_project/questions.json", "app/agent/more_cases.json"])
def test_a_new_file_is_named(copy: Path, name: str) -> None:
    (copy / name).parent.mkdir(exist_ok=True)
    (copy / name).write_text("[]", encoding="utf-8")
    [found] = changes(copy)
    assert found.startswith("new: ") and found.endswith(f"  {name}")


def test_a_deleted_file_is_named(copy: Path) -> None:
    (copy / "eval/agent/golden.json").unlink()
    assert changes(copy) == ["deleted: eval/agent/golden.json"]


def test_a_new_result_is_not_a_change(copy: Path) -> None:
    (copy / "eval/agent/results").mkdir()
    (copy / "eval/agent/results/run.json").write_text("{}", encoding="utf-8")
    assert changes(copy) == []


def test_a_changed_target_or_limit_is_named(copy: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lower = {**golden_report.TARGETS, "task_success": ("Task success rate", "at least 85%", 0.5)}
    with monkeypatch.context() as patch:
        patch.setattr(golden_report, "TARGETS", lower)
        [found] = changes(copy)
        assert found.endswith(TARGETS_LINE)
    monkeypatch.setattr(golden_report, "COST_LIMITS", golden_report.COST_LIMITS[:1])
    [found] = changes(copy)
    assert found.endswith(TARGETS_LINE)
