import pytest

from app.ask_notes import best_search
from app.ask_notes.retrieve import RetrievedChunk
from app.core.search_filters import SearchFilters


def test_uses_project_3_chosen_pipeline() -> None:
    best_search.retriever.cache_clear()
    built = best_search.retriever("nomic-embed-text", "demo")
    assert built.name == "weighted-0.7+minilm"
    assert best_search.retriever("nomic-embed-text", "demo") is built  # built once, MiniLM loaded once
    best_search.retriever.cache_clear()


def test_passes_question_top_k_and_filters(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[object, ...]] = []

    class Fake:
        def search(self, question: str, top_k: int, filters: SearchFilters | None = None) -> list[RetrievedChunk]:
            seen.append((question, top_k, filters))
            return []

    monkeypatch.setattr(best_search, "retriever", lambda embed_model, user_id, documents: Fake())
    filters = SearchFilters(min_severity=5)
    assert best_search.best_search("knee?", "nomic-embed-text", filters, 5, "demo") == []
    assert seen == [("knee?", 5, filters)]


def test_the_journal_can_ask_for_notes_only(monkeypatch: pytest.MonkeyPatch) -> None:
    scopes: list[bool] = []

    class Fake:
        def search(self, question: str, top_k: int, filters: SearchFilters | None = None) -> list[RetrievedChunk]:
            return []

    def retriever(embed_model: str, user_id: str, documents: bool) -> Fake:
        scopes.append(documents)
        return Fake()

    monkeypatch.setattr(best_search, "retriever", retriever)
    best_search.best_search("knee?", "nomic-embed-text", None, 5, "demo", documents=False)
    best_search.best_search("knee?", "nomic-embed-text", None, 5, "demo")
    assert scopes == [False, True]  # the answer still searches PDFs by default
