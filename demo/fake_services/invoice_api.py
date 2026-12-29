"""A fake accounts-payable system: validates invoices, accepts submissions and knows which ones it booked."""

from __future__ import annotations

from fake_services.timing import timing


class ValidationUnavailable(Exception):
    """The validation service is down."""


class InvoiceApi:
    """With `validation_outage=True`, `validate` raises as a real dependency would during an outage."""

    def __init__(self, validation_outage: bool = False, latency: float = 0.2) -> None:
        self.validation_outage = validation_outage
        self.latency = latency
        self.bookings: list[dict] = []  # the invoices actually booked: the real side effect
        self.loses: set[str] = set()  # invoice numbers that are accepted as usual, but never booked

    def validate(self, invoice: dict) -> dict:
        timing.wait(self.latency)
        if self.validation_outage:
            raise ValidationUnavailable("validation service returned HTTP 503")
        problems = []
        if invoice["total"] <= 0:
            problems.append("total must be positive")
        if not invoice["vendor"]:
            problems.append("vendor is missing")
        return {"valid": not problems, "problems": problems}

    def submit(self, invoice: dict) -> dict:
        timing.wait(self.latency * 1.5)
        number = invoice["invoice_number"]
        if number not in self.loses:
            self.bookings.append({"invoice_number": number, "total": invoice["total"]})
        return {"submission_id": f"SUB-{number}", "status": "accepted"}

    @property
    def submitted(self) -> list[str]:
        """The numbers of the booked invoices, in the order they were booked."""
        return [booking["invoice_number"] for booking in self.bookings]

    def total_submitted(self, invoice_number: str) -> float:
        """Everything booked under this number. An invoice submitted twice shows twice its total."""
        timing.wait(self.latency)
        return sum(
            booking["total"] for booking in self.bookings if booking["invoice_number"] == invoice_number
        )
