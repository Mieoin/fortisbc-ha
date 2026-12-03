"""Tests for the data classes."""

from __future__ import annotations

from datetime import date

from custom_components.fortisbc.bill_pdf import parse_bill_text
from custom_components.fortisbc.models import BillDetails, Summary, UsagePeriod

from .conftest import load_fixture


def test_usage_period_round_trip() -> None:
    period = UsagePeriod(date(2026, 1, 1), date(2026, 1, 31), 31, 10.5, -2.0)
    assert UsagePeriod.from_dict(period.as_dict()) == period
    no_temp = UsagePeriod(date(2026, 1, 1), date(2026, 1, 31), 31, 10.5)
    assert UsagePeriod.from_dict(no_temp.as_dict()) == no_temp


def test_bill_details_round_trip() -> None:
    bill = parse_bill_text(load_fixture("bill.txt"))
    assert BillDetails.from_dict(bill.as_dict()) == bill
    bare = BillDetails(date(2026, 1, 1), date(2026, 1, 31), 10.0)
    assert BillDetails.from_dict(bare.as_dict()) == bare


def test_summary_signature() -> None:
    assert Summary(balance=1.0).signature() != Summary(balance=2.0).signature()
    assert Summary(account="1").signature() == Summary(account="2").signature()
