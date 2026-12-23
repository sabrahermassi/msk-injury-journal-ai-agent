"""The Journal endpoints: request checks and wiring. Fake queries: no database, no model."""

from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api import app
from app.core.users import ONLY_USER
from app.journal.notes import JournalNote, TimelinePoint
from app.semantic_search.search import SearchFilters

client = TestClient(app, base_url="http://localhost")
NOTE = JournalNote(id=5, text="knee pain after running", body_part="knee", severity=4,
                   note_date=date(2026, 3, 3), score=None)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    received: list[dict[str, Any]] = []

    def fake(user_id: str, filters: SearchFilters | None, query: str | None, embed_model: str | None) -> list[JournalNote]:
        assert user_id == ONLY_USER
        received.append({"filters": filters, "query": query, "embed_model": embed_model})
        return [NOTE]

    monkeypatch.setattr("app.journal.router.journal_notes", fake)
    monkeypatch.setenv("EMBED_MODEL", "nomic-embed-text")
    return received


def test_filters_only_lists_without_the_embedding_model(calls: list[dict[str, Any]]) -> None:
    response = client.post("/journal", json={"filters": {"body_part": "knee", "date_from": "2026-03-01"}})
    assert response.status_code == 200
    assert response.json() == [{**NOTE.model_dump(mode="json")}]
    assert calls == [{"filters": SearchFilters(body_part="knee", date_from=date(2026, 3, 1)),
                      "query": None, "embed_model": None}]


@pytest.mark.parametrize("query", [None, "", "   "])
def test_no_text_means_newest_first(query: str | None, calls: list[dict[str, Any]]) -> None:
    client.post("/journal", json={"query": query})
    assert calls[0]["query"] is None and calls[0]["embed_model"] is None


def test_text_is_ranked_with_the_embedding_model(calls: list[dict[str, Any]]) -> None:
    client.post("/journal", json={"query": "  pain after running "})
    assert calls[0]["query"] == "pain after running" and calls[0]["embed_model"] == "nomic-embed-text"


@pytest.mark.parametrize("body", [
    {"query": "knee\x00"},
    {"filters": {"body_part": "knee\x00"}},
    {"query": "x" * 1001},
    {"filters": {"body_part": "x" * 201}},
    {"filters": {"min_severity": 11}},
    {"filters": {"date_from": "15/10/2026"}},
    {"filters": {"severity": 5}},
    {"user_id": "someone-else"},
])
def test_bad_requests_are_rejected_before_the_database(body: dict[str, Any], calls: list[dict[str, Any]]) -> None:
    assert client.post("/journal", json=body).status_code == 422
    assert calls == []


def test_body_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.journal.router.body_parts", lambda user_id: ["ankle", "knee"] if user_id == ONLY_USER else [])
    assert client.get("/journal/body-parts").json() == ["ankle", "knee"]


@pytest.mark.parametrize("method, path", [("POST", "/search"), ("GET", "/body-parts")])
def test_project_1_search_endpoints_are_gone(method: str, path: str) -> None:
    assert client.request(method, path, json={"query": "knee"}).status_code == 404


def test_timeline(monkeypatch: pytest.MonkeyPatch) -> None:
    point = TimelinePoint(note_id=5, note_date=date(2026, 3, 3), body_part="knee", severity=4)
    monkeypatch.setattr("app.journal.router.timeline", lambda user_id: [point] if user_id == ONLY_USER else [])
    assert client.get("/journal/timeline").json() == [
        {"note_id": 5, "note_date": "2026-03-03", "body_part": "knee", "severity": 4}]
