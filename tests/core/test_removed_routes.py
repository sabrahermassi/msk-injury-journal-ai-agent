"""Routes that must stay gone: they saved notes to a JSON file with no user attached."""

import pytest
from fastapi.testclient import TestClient

from app.api import app


@pytest.mark.parametrize("path", ["/index", "/extract"])
def test_old_route_answers_404(path: str) -> None:
    response = TestClient(app, base_url="http://localhost").post(path, json={})
    assert response.status_code == 404
