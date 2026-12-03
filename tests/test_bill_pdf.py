"""Tests for reading bill PDFs."""

from __future__ import annotations

from datetime import date
import logging

import pytest

from custom_components.fortisbc.bill_pdf import parse_bill_pdf, parse_bill_text, pdf_text
from custom_components.fortisbc.models import LineItem, MeterReading

from .conftest import load_fixture, make_pdf


def test_parse_bill_text() -> None:
    bill = parse_bill_text(load_fixture("bill.txt"))
    assert (bill.start, bill.end) == (date(2026, 10, 10), date(2026, 11, 10))
    assert bill.total == 126.99
    assert bill.bill_date == date(2026, 11, 10)
    assert bill.due_date == date(2026, 12, 2)
    assert bill.gj == 12.8
    assert bill.rng_gj == 0.3
    assert bill.items == [
        LineItem("basic", 32, 0.4216, 13.49),
        LineItem("delivery", 12.8, 5.0, 64.0),
        LineItem("storage_transport", 8.0, 2.0, 16.0),
        LineItem("storage_transport", 4.8, 2.5, 12.0),
        LineItem("cost_of_gas", 12.5, 1.2, 15.0),
    ]
    # Printed with "CR", but the lines only add up with the levy as a charge
    assert bill.levy_pct == 0.4
    assert bill.levy_amount == 0.48
    assert (bill.gst_pct, bill.gst_amount) == (5.0, 6.02)
    assert bill.reading == MeterReading(2108, date(2026, 11, 10), False)
    assert bill.previous_reading == MeterReading(2000, date(2026, 10, 9), True)
    assert bill.conversion_factor == 0.1185
    assert bill.basic_charge_rate == 0.4216
    assert bill.rate("storage_transport") == 2.5  # the rate in force at the end
    assert bill.variable_rate == 8.7
    assert bill.variable_rate_incl_tax == round(8.7 * 1.054, 4)


def test_levy_credit() -> None:
    """A real credit (the lines add up only when it is subtracted) stays negative."""
    text = (
        "Gas charges: Oct 10 - Nov 10, 2026 Basic charge (10 days at 1.00 per day) ___ $10.00 "
        "BC clean energy levy (1.00% of amounts)___$1.00CR GST (5% of amounts)___ $0.50 "
        "Total gas charges ___ $9.50 Due Dec 2, 2026"
    )
    bill = parse_bill_text(text)
    assert bill.levy_amount == -1.0
    assert bill.due_date == date(2026, 12, 2)
    assert bill.gj is None
    assert bill.variable_rate is None
    assert bill.variable_rate_incl_tax is None


def test_minimal_bill() -> None:
    bill = parse_bill_text(
        "Billing period: Oct 10 - Nov 10, 2026 Total gas charges $1.00 Delivery (2 GJ at 1 per GJ) $2.00"
    )
    assert bill.total == 1.0
    assert bill.gj == 2.0
    assert bill.items == [LineItem("delivery", 2.0, 1.0, 2.0)]
    assert bill.levy_amount is None
    assert bill.reading is None
    assert bill.basic_charge_rate is None


def test_storage_only_quantity() -> None:
    bill = parse_bill_text(
        "Gas charges: Oct 10 - Nov 10, 2026 Storage and transport (3.0 GJ at 2.0 per GJ) $6.00 Total gas charges $6.00"
    )
    assert bill.gj == 3.0
    assert bill.rng_gj is None


@pytest.mark.parametrize("text", ["nothing here", "Gas charges: Oct 10 - Nov 10, 2026", "Total gas charges $1.00"])
def test_not_a_bill(text: str) -> None:
    with pytest.raises(ValueError, match="layout"):
        parse_bill_text(text)


def test_pdf(bill_pdf: bytes) -> None:
    logging.getLogger("pypdf").setLevel(logging.INFO)
    bill = parse_bill_pdf(bill_pdf)
    assert bill.total == 126.99
    assert bill.variable_rate == 8.7
    assert logging.getLogger("pypdf").level == logging.INFO  # restored


def test_pdf_text_errors() -> None:
    with pytest.raises(ValueError, match="unreadable PDF"):
        pdf_text(b"not a pdf at all")
    assert "Hello" in pdf_text(make_pdf(["Hello"]))
