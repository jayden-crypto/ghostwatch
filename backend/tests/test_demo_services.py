"""The demo's fake shop and invoice service as the systems that know what really happened.

What a call answers and what is booked are two different things: a service can lose a booking and still
answer as if all went well, as a real one can.
"""

import importlib
from types import SimpleNamespace

import pytest

from app.config import REPO_ROOT

INVOICE = {"invoice_number": "INV-1", "vendor": "Northwind Paper", "total": 1280.5, "currency": "USD"}


@pytest.fixture
def services(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    monkeypatch.syspath_prepend(str(REPO_ROOT / "demo"))
    return SimpleNamespace(
        orders=importlib.import_module("fake_services.orders_api").OrdersApi(latency=0),
        invoices=importlib.import_module("fake_services.invoice_api").InvoiceApi(latency=0),
    )


def test_the_shop_says_what_was_refunded_for_an_order(services: SimpleNamespace) -> None:
    orders = services.orders
    orders.refund("ORD-3101", 42.0)
    assert orders.total_refunded("ORD-3101") == 42.0
    assert orders.total_refunded("ORD-3103") == 0

    orders.refund("ORD-3101", 42.0)  # paid twice: the total shows it, a look at the first booking wouldn't
    assert orders.total_refunded("ORD-3101") == 84.0


def test_the_shop_can_lose_a_refund_and_still_report_it(services: SimpleNamespace) -> None:
    orders = services.orders
    booked = orders.refund("ORD-3103", 189.0)
    orders.loses.add("ORD-3103")
    assert orders.refund("ORD-3103", 189.0) == booked  # the caller can't tell
    assert orders.total_refunded("ORD-3103") == 189.0  # only the first one
    orders.refund("ORD-3101", 42.0)
    assert orders.refunded == ["ORD-3103", "ORD-3101"]  # other orders are booked as usual


def test_the_invoice_service_says_what_was_submitted(services: SimpleNamespace) -> None:
    invoices = services.invoices
    assert invoices.total_submitted("INV-1") == 0
    accepted = invoices.submit(INVOICE)
    assert invoices.total_submitted("INV-1") == 1280.5

    invoices.loses.add("INV-2")
    assert invoices.submit({**INVOICE, "invoice_number": "INV-2"})["status"] == accepted["status"]
    assert invoices.total_submitted("INV-2") == 0
    assert invoices.submitted == ["INV-1"]


def test_resetting_the_services_ends_the_losses(services: SimpleNamespace) -> None:
    scenarios = importlib.import_module("scenarios")
    scenarios.invoice_processor.invoices.loses.add("INV-2041")
    scenarios.reset_services()
    assert not scenarios.invoice_processor.invoices.loses
