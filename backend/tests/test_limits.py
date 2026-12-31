"""What one person, and everybody without a valid link, may ask of the share gateway."""

import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app import limits
from app.limits import Allowance, GatewayLimitsMiddleware
from app.models import Execution
from app.services import share
from tests.test_share import assert_error, browser, execution, gateway, join, mint  # noqa: F401


def test_an_allowance_fills_up_again(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 100.0
    monkeypatch.setattr(limits.time, "monotonic", lambda: now)
    allowance = Allowance(2, 0.5)
    assert [allowance.take(), allowance.take()] == [None, None]
    assert allowance.take() == pytest.approx(2.0)
    now = 102.0
    assert allowance.take() is None
    assert allowance.take() == pytest.approx(2.0)


def test_strangers_cannot_keep_out_who_has_joined(
    db_client: TestClient,
    gateway: FastAPI,  # noqa: F811
    execution: Execution,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(limits, "STRANGERS", (5, 0.001))
    token = mint(db_client, execution).token
    dana, stranger = browser(gateway), browser(gateway)
    assert join(dana, token).status_code == 200
    assert dana.get("/share/session").status_code == 200
    answers = [join(stranger, f"gws_{guess}") for guess in range(5)]
    assert [answer.status_code for answer in answers] == [401, 401, 401, 429, 429]
    assert_error(answers[-1], 429, "rate_limited")
    assert int(answers[-1].headers["retry-after"]) > 0
    assert dana.get("/share/session").status_code == 200


def test_one_person_cannot_send_without_end(
    db_client: TestClient,
    gateway: FastAPI,  # noqa: F811
    execution: Execution,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(limits, "PER_PERSON", (4, 0.001))
    monkeypatch.setattr(limits, "PER_PERSON_STEERING", (1, 0.001))
    token = mint(db_client, execution, role="controller").token
    dana, kim = browser(gateway), browser(gateway)
    assert join(dana, token).status_code == join(kim, token, "Kim").status_code == 200
    assert dana.get("/share/session").status_code == 200  # from here on the gateway knows them
    instruct = {"action": "instruct", "text": "Slow down.", "client_request_id": "a"}
    assert dana.post("/share/interventions", json=instruct).status_code == 201
    assert_error(dana.post("/share/interventions", json=instruct), 429, "rate_limited")
    assert [dana.get("/share/session").status_code for _ in range(3)] == [200, 200, 429]
    assert kim.get("/share/session").status_code == 200


def test_open_streams_are_counted_until_they_end(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(limits, "STREAMS_PER_PERSON", 2)

    async def main() -> None:
        end = asyncio.Event()
        started = []

        async def app(scope: dict, receive: object, send: object) -> None:
            started.append(scope)
            await end.wait()

        async def send(message: dict) -> None:
            sent.append(message)

        sent: list[dict] = []
        guarded = GatewayLimitsMiddleware(app)

        def watch(cookie: str) -> asyncio.Task:
            headers = [(b"host", b"x"), (b"cookie", f"gw_participant={cookie}".encode())]
            scope = {"type": "http", "method": "GET", "path": "/api/v1/share/stream", "headers": headers}
            return asyncio.create_task(guarded({**scope, "query_string": b""}, None, send))

        streams = [watch("dana"), watch("dana"), watch("dana"), watch("kim")]
        await asyncio.sleep(0.05)
        assert len(started) == 3
        assert sent[0]["status"] == 429
        end.set()
        await asyncio.gather(*streams)
        assert not guarded.streams
        await watch("dana")
        assert len(started) == 4

    asyncio.run(main())


def test_a_link_can_be_full(
    db_client: TestClient,
    db_session: Session,
    gateway: FastAPI,  # noqa: F811
    execution: Execution,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(share, "MAX_PEOPLE", 1)
    token = mint(db_client, execution).token
    dana = browser(gateway)
    assert join(dana, token).status_code == 200
    assert_error(join(browser(gateway), token), 409, "conflict")
    assert join(dana, token).status_code == 200  # who has a seat keeps it
