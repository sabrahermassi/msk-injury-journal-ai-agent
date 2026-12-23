from datetime import date

from fastapi.testclient import TestClient

from app.api import app
from app.journal import router
from app.journal.summary import Summary

client = TestClient(app, base_url="http://localhost")


def test_the_dates_reach_the_summary(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    seen: dict[str, date | None] = {}

    def fake(user_id: str = "demo", date_from: date | None = None, date_to: date | None = None) -> Summary:
        seen.update(date_from=date_from, date_to=date_to)
        return Summary(injuries=[])

    monkeypatch.setattr(router, "summary", fake)
    response = client.get("/journal/summary", params={"date_from": "2026-03-01", "date_to": "2026-03-31"})
    assert response.status_code == 200 and response.json() == {"injuries": []}
    assert seen == {"date_from": date(2026, 3, 1), "date_to": date(2026, 3, 31)}


def test_a_bad_date_or_a_backwards_range_is_refused(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(router, "summary", lambda **_: Summary(injuries=[]))
    assert client.get("/journal/summary", params={"date_from": "not-a-date"}).status_code == 422
    assert client.get("/journal/summary", params={"date_from": "2026-04-01", "date_to": "2026-03-01"}).status_code == 422
