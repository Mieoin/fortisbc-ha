"""Data update coordinator for FortisBC."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import logging
from typing import Any

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import FortisBCAuthError, FortisBCClient, FortisBCCodeRequired, FortisBCError
from .bill_pdf import parse_bill_pdf
from .const import DETAILS_MAX_AGE, DOMAIN, HISTORY_MONTHS, STORAGE_VERSION, UPDATE_INTERVAL
from .models import BillDetails, BillEntry, Payment, Summary, UsagePeriod
from .statistics import AccountStatistics, async_import_statistics, merge_ranges

_LOGGER = logging.getLogger(__name__)

#: Payments kept (the newest); only the last one is shown.
KEEP_PAYMENTS = 24


def create_client(hass: HomeAssistant, username: str, password: str, account: str | None = None) -> FortisBCClient:
    """A client with its own cookie jar (the sign-in sets many cookies; keep them apart).

    The client owns the session and releases it in ``async_close`` (config flow and unload alike),
    hence ``auto_cleanup=False``.
    """
    session = async_create_clientsession(hass, auto_cleanup=False, cookie_jar=aiohttp.CookieJar())
    return FortisBCClient(session, username, password, account)


def storage_key(entry_id: str) -> str:
    """Where an entry keeps its billing history."""
    return f"{DOMAIN}.{entry_id}"


@dataclass(frozen=True, slots=True)
class Bill:
    """A bill: the history page's entry and, once its PDF was read, the details."""

    start: date
    end: date
    amount: float | None
    details: BillDetails | None = None

    @property
    def total(self) -> float | None:
        """The bill's gas charges (from the PDF when read, else the history page)."""
        return self.details.total if self.details else self.amount

    def as_dict(self) -> dict[str, Any]:
        """JSON-friendly form for storage."""
        return {
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "amount": self.amount,
            "details": self.details.as_dict() if self.details else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Bill:
        """Inverse of as_dict."""
        return cls(
            start=date.fromisoformat(data["start"]),
            end=date.fromisoformat(data["end"]),
            amount=data.get("amount"),
            details=BillDetails.from_dict(data["details"]) if data.get("details") else None,
        )


@dataclass(slots=True)
class FortisBCData:
    """What the sensors show."""

    summary: Summary
    periods: list[UsagePeriod] = field(default_factory=list)
    bills: list[Bill] = field(default_factory=list)
    payments: list[Payment] = field(default_factory=list)
    interval_rows: int = 0
    details_updated: datetime | None = None

    @property
    def last_period(self) -> UsagePeriod | None:
        """The most recent billing period."""
        return self.periods[-1] if self.periods else None

    @property
    def latest_details(self) -> BillDetails | None:
        """The newest bill whose PDF was read."""
        return next((bill.details for bill in reversed(self.bills) if bill.details), None)


type FortisBCConfigEntry = ConfigEntry[FortisBCCoordinator]


class FortisBCCoordinator(DataUpdateCoordinator[FortisBCData]):
    """Checks the portal twice a day; reads the history pages only when something changed."""

    config_entry: FortisBCConfigEntry

    def __init__(self, hass: HomeAssistant, entry: FortisBCConfigEntry, client: FortisBCClient) -> None:
        """Set up the coordinator."""
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=UPDATE_INTERVAL)
        self.client = client
        self.store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, storage_key(entry.entry_id))
        self.periods: list[UsagePeriod] = []
        self.bills: list[Bill] = []
        self.payments: list[Payment] = []
        self.interval_rows = 0
        self.details_updated: datetime | None = None
        self.summary_signature: str | None = None
        self.statistics_fingerprint: dict[str, Any] | None = None
        self._statistics_checked = False

    async def async_load(self) -> None:
        """Read the stored billing history."""
        stored = await self.store.async_load() or {}
        self.periods = [UsagePeriod.from_dict(item) for item in stored.get("periods", [])]
        self.bills = [Bill.from_dict(item) for item in stored.get("bills", [])]
        self.payments = [
            Payment(date.fromisoformat(item["date"]), float(item["amount"])) for item in stored.get("payments", [])
        ]
        self.interval_rows = int(stored.get("interval_rows", 0))
        updated = stored.get("details_updated")
        self.details_updated = dt_util.parse_datetime(updated) if updated else None
        self.summary_signature = stored.get("summary_signature")
        self.statistics_fingerprint = stored.get("statistics")

    async def _async_save(self) -> None:
        await self.store.async_save(
            {
                "periods": [period.as_dict() for period in self.periods],
                "bills": [bill.as_dict() for bill in self.bills],
                "payments": [{"date": p.date.isoformat(), "amount": p.amount} for p in self.payments],
                "interval_rows": self.interval_rows,
                "details_updated": self.details_updated.isoformat() if self.details_updated else None,
                "summary_signature": self.summary_signature,
                "statistics": self.statistics_fingerprint,
            }
        )

    def _details_due(self, summary: Summary) -> bool:
        if not self.periods or self.details_updated is None:
            return True
        if summary.signature() != self.summary_signature:
            return True
        return dt_util.utcnow() - self.details_updated >= DETAILS_MAX_AGE

    async def _async_update_data(self) -> FortisBCData:
        try:
            summary = await self.client.async_get_summary()
            account = self.client.account or summary.account or ""
            refreshed = False
            if self._details_due(summary):
                await self._async_refresh_details()
                self.summary_signature = summary.signature()
                refreshed = True
        except (FortisBCAuthError, FortisBCCodeRequired) as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except FortisBCError as err:
            raise UpdateFailed(str(err)) from err
        before = self.statistics_fingerprint
        if refreshed or not self._statistics_checked:
            await self._async_import_statistics(account)
        if refreshed or self.statistics_fingerprint != before:
            await self._async_save()
        return FortisBCData(
            summary=summary,
            periods=list(self.periods),
            bills=list(self.bills),
            payments=list(self.payments),
            interval_rows=self.interval_rows,
            details_updated=self.details_updated,
        )

    async def _async_refresh_details(self) -> None:
        """Usage history, the usage download, bill & payment history and new bill PDFs."""
        today = dt_util.now().date()
        since = today - timedelta(days=HISTORY_MONTHS * 31)
        fresh = await self.client.async_get_usage(since, today)
        self.periods = merge_ranges(self.periods, fresh)

        try:
            rows = await self.client.async_get_interval_rows(self.periods[0].start if self.periods else since, today)
        except FortisBCError as err:
            _LOGGER.debug("Usage download not available: %s", err)
        else:
            if rows and not self.interval_rows:
                _LOGGER.info(
                    "FortisBC now offers detailed (daily or hourly) usage for this account; this version "
                    "still spreads each billing period evenly. Please report it so it can be used"
                )
            self.interval_rows = len(rows)

        entries, payments = await self.client.async_get_bill_history(HISTORY_MONTHS)
        known = {(bill.start, bill.end): bill for bill in self.bills}
        fresh_bills = [await self._async_bill(entry, known.get((entry.start, entry.end))) for entry in entries]
        self.bills = merge_ranges(self.bills, fresh_bills)
        seen = {(p.date, p.amount) for p in payments}
        self.payments = sorted(
            [*payments, *(p for p in self.payments if (p.date, p.amount) not in seen)], key=lambda p: p.date
        )[-KEEP_PAYMENTS:]
        self.details_updated = dt_util.utcnow()

    async def _async_bill(self, entry: BillEntry, known: Bill | None) -> Bill:
        """The bill with its PDF details (read once; the stored copy is reused afterwards)."""
        if known is not None and known.details is not None and known.amount == entry.amount:
            return known
        details = None
        if entry.pdf_url:
            try:
                pdf = await self.client.async_get_bill_pdf(entry)
                details = await self.hass.async_add_executor_job(parse_bill_pdf, pdf)
            except FortisBCError as err:
                _LOGGER.warning("Could not fetch the bill for the period ending %s: %s", entry.end, err)
            except ValueError as err:
                _LOGGER.warning("Could not read the bill for the period ending %s: %s", entry.end, err)
        if details is not None and (details.start, details.end) != (entry.start, entry.end):
            _LOGGER.warning("The PDF for the bill ending %s shows another billing period; not used", entry.end)
            details = None
        return Bill(entry.start, entry.end, entry.amount, details)

    async def _async_import_statistics(self, account: str) -> None:
        self.statistics_fingerprint = await async_import_statistics(
            self.hass,
            AccountStatistics(account),
            dt_util.get_default_time_zone(),
            [(p.start, p.end, p.gj) for p in self.periods],
            [(b.start, b.end, b.total) for b in self.bills if b.total is not None],
            self.statistics_fingerprint,
        )
        self._statistics_checked = True
