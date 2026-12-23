"""What made an eval result (app/core/run_record.py). No Ollama: the digests are faked."""

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core import run_record as record

HASHES = Path("tests/fixed_evals.sha256")


def test_a_file_has_the_same_hash_and_name_as_in_the_lock_on_the_evals() -> None:
    saved = {line.split("  ", 1)[1]: line.split("  ", 1)[0] for line in HASHES.read_text(encoding="utf-8").splitlines()}
    [(name, digest)] = record.file_hashes([Path("eval/agent/golden.json")]).items()
    assert name == "eval/agent/golden.json" and saved[name] == digest


def test_a_changed_question_file_gets_another_hash(tmp_path: Path) -> None:
    file = tmp_path / "cases.json"
    file.write_text("[1]", encoding="utf-8")
    before = record.file_hashes([file])
    file.write_text("[2]", encoding="utf-8")
    assert before.keys() == {"cases.json"} and record.file_hashes([file]) != before


def test_the_record_names_every_model_that_was_set_and_the_judge(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(record, "model_digests", lambda names: {name: f"sha-{name}" for name in names})
    monkeypatch.setenv("LLM_MODEL", "llm")
    monkeypatch.setenv("EMBED_MODEL", "embed")
    monkeypatch.delenv("GUARD_MODEL", raising=False)
    made = record.run_record([], rerankers=["minilm"], judge_model="judge")
    assert made["models"] == {"LLM_MODEL": "llm", "EMBED_MODEL": "embed", "GUARD_MODEL": None, "JUDGE_MODEL": "judge"}
    assert made["model_digests"] == {"llm": "sha-llm", "embed": "sha-embed", "judge": "sha-judge"}
    assert made["rerankers"] == {"minilm": "version not recorded"}


def test_a_digest_is_found_with_or_without_latest_and_is_none_when_ollama_is_down(monkeypatch: pytest.MonkeyPatch) -> None:
    listed = SimpleNamespace(models=[SimpleNamespace(model="embed:latest", digest="e1"), SimpleNamespace(model="llm:3b", digest="l1")])
    monkeypatch.setenv("OLLAMA_URL", "http://unused")
    monkeypatch.setattr("ollama.Client", lambda host: SimpleNamespace(list=lambda: listed))
    assert record.model_digests(["embed", "llm:3b", "gone"]) == {"embed": "e1", "llm:3b": "l1", "gone": None}

    def down(host: str) -> None:
        raise ConnectionError

    monkeypatch.setattr("ollama.Client", down)
    assert record.model_digests(["embed"]) == {"embed": None}


def test_uncommitted_code_is_noticed_but_a_new_results_file_is_not(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args],
                       cwd=tmp_path, check=True, capture_output=True)

    monkeypatch.setattr(record, "ROOT", tmp_path)
    assert record.git_commit() is None and record.uncommitted_changes() is None  # not a repository
    for name in ("app/prompt.py", "eval/results.json", "pyproject.toml", "uv.lock"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("1", encoding="utf-8")
    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "first")
    (tmp_path / "eval" / "new-results.json").write_text("2", encoding="utf-8")
    assert record.uncommitted_changes() is False
    (tmp_path / "app" / "prompt.py").write_text("2", encoding="utf-8")
    assert record.uncommitted_changes() is True
