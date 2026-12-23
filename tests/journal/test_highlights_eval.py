"""The highlights eval saves what made its numbers. No database and no model: both are faked."""

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from app.core import run_record
from app.journal import highlights_eval


def test_the_results_say_which_questions_code_and_models_made_them(monkeypatch: pytest.MonkeyPatch) -> None:
    saved = SimpleNamespace(fetchone=lambda: (1,))
    monkeypatch.setattr(highlights_eval, "connect", lambda: nullcontext(SimpleNamespace(execute=lambda *args: saved)))
    monkeypatch.setattr(highlights_eval, "highlights", lambda **kwargs: SimpleNamespace(status="ok", highlights=[], dropped=0))
    monkeypatch.setattr(run_record, "model_digests", lambda names: {name: "sha" for name in names})
    monkeypatch.setattr(run_record, "git_commit", lambda: "abc123")
    monkeypatch.setenv("LLM_MODEL", "fake-llm")
    made = highlights_eval.run()["made_with"]
    assert made["question_files"].keys() == {"eval/journal/highlights.json"}
    assert made["git_commit"] == "abc123" and made["model_digests"]["fake-llm"] == "sha"
