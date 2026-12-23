"""FastAPI loads MiniLM when it starts. Fake loader: no PyTorch, no download."""

import pytest

from app.ask_notes import best_search
from app.rag_evals.cross_encoder import MODELS


def test_warm_up_loads_the_reranker_of_the_best_search(monkeypatch: pytest.MonkeyPatch) -> None:
    loaded: list[str] = []
    monkeypatch.setattr(best_search, "load_scorer", loaded.append)
    best_search.warm_up()
    assert loaded == [MODELS["minilm"]]


def test_a_model_that_cannot_load_does_not_stop_the_app(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(model_id: str) -> None:
        raise OSError("no network")

    monkeypatch.setattr(best_search, "load_scorer", fail)
    best_search.warm_up()  # no exception: the first search tries again
