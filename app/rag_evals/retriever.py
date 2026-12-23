"""The interface every search method follows, in its own file so the methods and `make_retriever` can both import it."""

from typing import Protocol

from app.ask_notes.retrieve import RetrievedChunk
from app.semantic_search.search import SearchFilters


class Retriever(Protocol):
    name: str

    def search(self, question: str, top_k: int, filters: SearchFilters | None = None) -> list[RetrievedChunk]:
        """The top_k chunks for the question, best first."""
        ...
