"""Requests that a web page on another site makes the browser send to the main API."""

import pytest
from fastapi.testclient import TestClient

DASHBOARD = "http://localhost:3000"


@pytest.mark.parametrize(
    "host",
    ["localhost:8000", "127.0.0.1:8001", "[::1]:8000", "192.168.1.20:8000", "app.localhost", "TESTSERVER"],
)
def test_our_own_names_and_addresses_are_answered(client: TestClient, host: str) -> None:
    assert client.get("/openapi.json", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize(
    "host", ["evil.example", "evil.example:8000", "localhost.evil.example", "127.0.0.1.nip.io", ""]
)
def test_a_foreign_name_is_refused(client: TestClient, host: str) -> None:
    response = client.get("/openapi.json", headers={"Host": host})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"


@pytest.mark.parametrize("origin", ["https://evil.example", "null", "http://localhost:4000"])
def test_a_foreign_page_cannot_change_anything(client: TestClient, origin: str) -> None:
    response = client.post("/api/v1/does-not-exist", headers={"Origin": origin})
    assert response.status_code == 403


@pytest.mark.parametrize("headers", [{}, {"Origin": DASHBOARD}, {"Origin": "http://testserver"}])
def test_the_dashboard_the_docs_page_and_programs_can(client: TestClient, headers: dict[str, str]) -> None:
    assert client.post("/api/v1/does-not-exist", headers=headers).status_code == 404
