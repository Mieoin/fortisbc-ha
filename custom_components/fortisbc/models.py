"""Plain data returned by the FortisBC client. No Home Assistant imports here."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any


@dataclass(frozen=True, slots=True)
class Account:
    """A natural gas account the login can see."""

    number: str
    #: Portal control that opens this account (a JSF command link id).
    link: str | None = None


@dataclass(slots=True)
class Summary:
    """The figures on the portal's account summary page."""

    account: str | None = None
    #: Amount owing now; negative for a credit.
    balance: float | None = None
    last_bill_amount: float | None = None
    #: When the last bill is due (or will be withdrawn, on pre-authorized payments).
    last_bill_due: date | None = None
    pre_authorized: bool | None = None
    next_bill_date: date | None = None
    last_payment_amount: float | None = None
    last_payment_date: date | None = None

    def signature(self) -> str:
        """A value that changes whenever anything on the summary changes."""
        return repr(
            (
                self.balance,
                self.last_bill_amount,
                self.last_bill_due,
                self.next_bill_date,
                self.last_payment_amount,
                self.last_payment_date,
            )
        )


@dataclass(frozen=True, slots=True)
class UsagePeriod:
    """Gas used in one billing period (dates inclusive)."""

    start: date
    end: date
    days: int
    gj: float
    avg_temp: float | None = None

    def as_dict(self) -> dict[str, Any]:
        """JSON-friendly form for storage."""
        return {
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "days": self.days,
            "gj": self.gj,
            "avg_temp": self.avg_temp,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> UsagePeriod:
        """Inverse of as_dict."""
        return cls(
            start=date.fromisoformat(data["start"]),
            end=date.fromisoformat(data["end"]),
            days=int(data["days"]),
            gj=float(data["gj"]),
            avg_temp=None if data.get("avg_temp") is None else float(data["avg_temp"]),
        )


@dataclass(frozen=True, slots=True)
class BillEntry:
    """A bill listed on the bill & payment history page."""

    start: date
    end: date
    amount: float | None
    #: Relative link to the bill PDF on the portal (session bound, not stored).
    pdf_url: str | None = None


@dataclass(frozen=True, slots=True)
class Payment:
    """A payment listed on the bill & payment history page."""

    date: date
    amount: float


@dataclass(frozen=True, slots=True)
class LineItem:
    """One gas charge line on a bill (a line is split when a rate changes mid-period)."""

    kind: str
    quantity: float
    rate: float
    amount: float


@dataclass(frozen=True, slots=True)
class MeterReading:
    """A meter reading printed on a bill."""

    value: int
    date: date
    estimated: bool


@dataclass(slots=True)
class BillDetails:
    """What the bill PDF says beyond the history page."""

    start: date
    end: date
    total: float
    bill_date: date | None = None
    due_date: date | None = None
    gj: float | None = None
    reading: MeterReading | None = None
    previous_reading: MeterReading | None = None
    conversion_factor: float | None = None
    items: list[LineItem] = field(default_factory=list)
    rng_gj: float | None = None
    levy_pct: float | None = None
    levy_amount: float | None = None
    gst_pct: float | None = None
    gst_amount: float | None = None

    def rate(self, kind: str) -> float | None:
        """The rate in force at the end of the period (the last line of that kind)."""
        rates = [item.rate for item in self.items if item.kind == kind]
        return rates[-1] if rates else None

    @property
    def basic_charge_rate(self) -> float | None:
        """Basic charge, $ per day."""
        return self.rate("basic")

    @property
    def variable_rate(self) -> float | None:
        """Delivery + storage & transport + cost of gas, $ per GJ before taxes."""
        parts = [self.rate(kind) for kind in ("delivery", "storage_transport", "cost_of_gas")]
        if any(part is None for part in parts):
            return None
        return round(sum(part for part in parts if part is not None), 4)

    @property
    def variable_rate_incl_tax(self) -> float | None:
        """Variable rate with GST and the BC clean energy levy, $ per GJ.

        Both are charged on the line items (not on each other), so they add up.
        """
        rate = self.variable_rate
        if rate is None:
            return None
        taxes = (self.gst_pct or 0.0) + (self.levy_pct or 0.0)
        return round(rate * (1 + taxes / 100), 4)

    def as_dict(self) -> dict[str, Any]:
        """JSON-friendly form for storage."""
        out = asdict(self)
        for key in ("start", "end", "bill_date", "due_date"):
            out[key] = out[key].isoformat() if out[key] else None
        for key in ("reading", "previous_reading"):
            if out[key]:
                out[key]["date"] = out[key]["date"].isoformat()
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BillDetails:
        """Inverse of as_dict."""

        def day(value: str | None) -> date | None:
            return date.fromisoformat(value) if value else None

        def reading(value: dict[str, Any] | None) -> MeterReading | None:
            if not value:
                return None
            return MeterReading(int(value["value"]), date.fromisoformat(value["date"]), bool(value["estimated"]))

        return cls(
            start=date.fromisoformat(data["start"]),
            end=date.fromisoformat(data["end"]),
            total=float(data["total"]),
            bill_date=day(data.get("bill_date")),
            due_date=day(data.get("due_date")),
            gj=data.get("gj"),
            reading=reading(data.get("reading")),
            previous_reading=reading(data.get("previous_reading")),
            conversion_factor=data.get("conversion_factor"),
            items=[LineItem(**item) for item in data.get("items", [])],
            rng_gj=data.get("rng_gj"),
            levy_pct=data.get("levy_pct"),
            levy_amount=data.get("levy_amount"),
            gst_pct=data.get("gst_pct"),
            gst_amount=data.get("gst_amount"),
        )
