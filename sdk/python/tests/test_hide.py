"""Values that are never sent, because of the name they are stored under."""

import json

import pytest

import ghostwatch as gw
from ghostwatch.execution import to_send


@pytest.fixture(autouse=True)
def _default_names():
    yield
    gw.hide_names(gw.HIDDEN_NAMES)


def test_known_secret_names_are_hidden_at_every_level() -> None:
    value = {"apiKey": "k", "user": {"PASSWORD": "p", "name": "Dana"}, "calls": [{"api-key": ["k"], "n": 1}]}
    assert to_send(value) == {
        "apiKey": "[hidden]",
        "user": {"PASSWORD": "[hidden]", "name": "Dana"},
        "calls": [{"api-key": "[hidden]", "n": 1}],
    }
    assert value["apiKey"] == "k"  # the agent's own value stays


def test_ordinary_values_and_empty_secrets_stay() -> None:
    value = {"tokens": 12, "password": None, "secret": False, "note": "my password is x"}
    assert to_send(value) == value


def test_other_names_can_be_chosen() -> None:
    gw.hide_names([*gw.HIDDEN_NAMES, "iban"])
    assert "DE00" not in json.dumps(to_send({"IBAN": "DE00", "password": "p"}))
    gw.hide_names([])
    assert to_send({"password": "p"}) == {"password": "p"}
