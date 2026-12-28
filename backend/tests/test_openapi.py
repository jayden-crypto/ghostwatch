"""The generated OpenAPI document: which endpoints exist, which need the key, and how errors are documented."""

import re
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import REPO_ROOT
from app.main import create_app
from app.share_gateway import create_share_app

# Every endpoint of the main API. This list is written by hand and not taken from the app on purpose: a new
# route fails these tests until somebody has decided here whether it needs the ingestion key.
NEEDS_KEY: set[tuple[str, str]] = {
    ("POST", "/agents"),
    ("POST", "/executions"),
    ("POST", "/executions/{execution_id}/events"),
    ("GET", "/executions/{execution_id}/commands"),
    ("POST", "/replays/{replay_id}/claim"),
}
NO_KEY: set[tuple[str, str]] = {
    ("GET", "/agents"),
    ("GET", "/agents/{agent_id}"),
    ("GET", "/anomalies"),
    ("GET", "/anomalies/{anomaly_id}"),
    ("PATCH", "/anomalies/{anomaly_id}"),
    ("GET", "/executions"),
    ("GET", "/executions/{execution_id}"),
    ("GET", "/executions/{execution_id}/control"),
    ("GET", "/executions/{execution_id}/events"),
    ("GET", "/executions/{execution_id}/interventions"),
    ("GET", "/executions/{execution_id}/presence"),
    ("POST", "/executions/{execution_id}/replay"),
    ("GET", "/executions/{execution_id}/share-links"),
    ("POST", "/executions/{execution_id}/share-links"),
    ("DELETE", "/executions/{execution_id}/share-links/{link_id}"),
    ("GET", "/executions/{execution_id}/trace"),
    ("GET", "/health"),
    ("GET", "/investigations"),
    ("GET", "/investigations/{execution_id}"),
    ("POST", "/investigations/{execution_id}"),
    ("GET", "/replays"),
    ("GET", "/replays/{replay_id}"),
    ("GET", "/stats/overview"),
    ("GET", "/stats/timeseries"),
}
# Everything the share gateway serves, which is all that people outside this machine can reach. Joining takes
# the link's token, everything else the cookie. That they do is tested in test_share.py.
SHARE: set[tuple[str, str]] = {
    ("POST", "/share/join"),
    ("GET", "/share/session"),
    ("GET", "/share/trace"),
    ("GET", "/share/events"),
    ("GET", "/share/control"),
    ("POST", "/share/heartbeat"),
    ("GET", "/share/interventions"),
    ("POST", "/share/interventions"),
    ("GET", "/share/hint"),
    ("GET", "/share/stream"),
}
# Planned for multiplayer M2 (docs/MULTIPLAYER_PLAN.md, section 10) and not built. docs/API.md has to say so.
NOT_IMPLEMENTED: set[tuple[str, str]] = {
    ("GET", "/executions/{execution_id}/control/changes"),
    ("POST", "/share/control/request"),
    ("POST", "/share/control/hand-off"),
    ("GET", "/share/control/changes"),
}


@pytest.fixture(scope="module")
def spec() -> dict[str, Any]:
    return create_app().openapi()


def operations(spec: dict[str, Any]) -> Iterator[tuple[str, str, dict[str, Any]]]:
    for path, methods in spec["paths"].items():
        for method, operation in methods.items():
            yield method.upper(), path.removeprefix("/api/v1"), operation


def test_the_main_api_serves_exactly_the_listed_endpoints(spec: dict[str, Any]) -> None:
    served = {(method, path) for method, path, _ in operations(spec)}
    assert served == NEEDS_KEY | NO_KEY
    assert not NEEDS_KEY & NO_KEY
    assert all(path.startswith("/api/v1/") for path in spec["paths"])


def test_the_share_gateway_serves_exactly_the_share_api() -> None:
    served = {(method, path) for method, path, _ in operations(create_share_app().openapi())}
    assert served == SHARE


def test_every_operation_is_described(spec: dict[str, Any]) -> None:
    tags = {tag["name"] for tag in spec["tags"]}
    for method, path, operation in operations(spec):
        where = f"{method} {path}"
        assert operation.get("summary"), where
        assert len(operation.get("description", "")) > 30, where
        assert operation.get("tags") and set(operation["tags"]) <= tags, where
        success = [response for status, response in operation["responses"].items() if status.startswith("2")]
        assert success and all("$ref" in r["content"]["application/json"]["schema"] for r in success), where


def test_errors_are_documented_in_the_error_envelope(spec: dict[str, Any]) -> None:
    assert "HTTPValidationError" not in spec["components"]["schemas"]
    assert "ValidationError" not in spec["components"]["schemas"]
    envelope = {"$ref": "#/components/schemas/ErrorEnvelope"}
    for method, path, operation in operations(spec):
        errors = {status: r for status, r in operation["responses"].items() if status[0] in "45"}
        assert "500" in errors, f"{method} {path}"
        for status, response in errors.items():
            assert response["content"]["application/json"]["schema"] == envelope, f"{method} {path} {status}"
            assert response["description"].startswith("`"), f"{method} {path} {status}: name the error code"
        has_parameters = bool(operation.get("parameters")) or "requestBody" in operation
        path_only = (
            all(p["in"] == "path" for p in operation.get("parameters", [])) and "requestBody" not in operation
        )
        if has_parameters and not path_only:
            assert "422" in errors, f"{method} {path} takes input but documents no validation error"
        if "{" in path:
            assert "404" in errors, f"{method} {path} takes an id but documents no 404"


def test_ingestion_endpoints_require_the_key_and_read_endpoints_do_not(spec: dict[str, Any]) -> None:
    assert spec["components"]["securitySchemes"] == {
        "IngestionKey": {
            "type": "http",
            "scheme": "bearer",
            "description": "The ingestion key (`GHOSTWATCH_API_KEY`). Required by the endpoints an SDK writes to.",
        }
    }
    for method, path, operation in operations(spec):
        secured = operation.get("security") == [{"IngestionKey": []}]
        assert secured == ((method, path) in NEEDS_KEY), f"{method} {path}"
        assert ("401" in operation["responses"]) == secured, f"{method} {path}"


def test_docs_pages_are_served() -> None:
    client = TestClient(create_app())
    assert client.get("/docs").status_code == 200
    document = client.get("/openapi.json").json()
    assert document["info"]["title"] == "Ghostwatch API"
    assert "docs/API.md" in document["info"]["description"]


def test_the_api_key_must_not_be_empty() -> None:
    from pydantic import ValidationError

    from app.config import Settings

    with pytest.raises(ValidationError):
        Settings(_env_file=None, ghostwatch_api_key="")


def test_docs_api_md_covers_every_endpoint(spec: dict[str, Any]) -> None:
    """docs/API.md is generated by scripts/api_docs.py; it must not fall behind the routes."""
    document = (REPO_ROOT / "docs" / "API.md").read_text(encoding="utf-8")
    not_implemented = document.split("## Not implemented")[1]
    for method, path in NEEDS_KEY | NO_KEY | SHARE | NOT_IMPLEMENTED:
        has_section = re.search(rf"^### `{method} {re.escape(path)}[`?]", document, re.MULTILINE) is not None
        assert has_section == ((method, path) not in NOT_IMPLEMENTED), (
            f"docs/API.md: section for {method} {path}"
        )
        assert (f"`{method} {path}`" in not_implemented) == ((method, path) in NOT_IMPLEMENTED), (
            f"{method} {path}"
        )
    assert "{{" not in document
