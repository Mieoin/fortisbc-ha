"""Long-term statistics for the Energy dashboard: gas used (GJ) and its cost (CAD).

FortisBC reads the meter about once a month, so all it reports is how much gas each billing
period used and what each bill came to. To give the Energy dashboard hourly rows, each period's
GJ and each bill's total are spread evenly over the period's hours (``spread_evenly``). That is
the only estimate in here: once FortisBC publishes daily or hourly readings (after the switch to
advanced meters), pass those as shorter intervals and the same code records them as they are.

Statistic ids: ``fortisbc:<account>_gas_consumption`` and ``fortisbc:<account>_gas_cost``.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
import logging
from typing import Any, Protocol

from homeassistant.components.recorder.models import StatisticData, StatisticMeanType, StatisticMetaData
from homeassistant.components.recorder.statistics import async_add_external_statistics, get_last_statistics
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.recorder import get_instance

from .const import CURRENCY, DOMAIN

_LOGGER = logging.getLogger(__name__)

HOUR = timedelta(hours=1)


class Ranged(Protocol):
    """Anything with an inclusive date range (usage periods, bills)."""

    @property
    def start(self) -> date:
        """First day."""

    @property
    def end(self) -> date:
        """Last day (inclusive)."""


@dataclass(frozen=True, slots=True)
class Interval:
    """An amount (GJ or CAD) used between two instants (end exclusive)."""

    start: datetime
    end: datetime
    value: float


def day_interval(start: date, end: date, value: float, tz: tzinfo) -> Interval:
    """An interval from local midnight on ``start`` to local midnight after ``end`` (inclusive dates)."""
    return Interval(
        datetime.combine(start, time.min, tz),
        datetime.combine(end + timedelta(days=1), time.min, tz),
        value,
    )


def spread_evenly(intervals: Iterable[Interval]) -> dict[datetime, float]:
    """Hourly amounts (UTC hour starts): each interval's value split evenly over its hours.

    Hours covered by more than one interval add up; partial hours count as whole ones.
    """
    hourly: dict[datetime, float] = {}
    for interval in intervals:
        if interval.end <= interval.start:
            continue
        first = interval.start.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        end = interval.end.astimezone(UTC)
        hours = []
        hour = first
        while hour < end:
            hours.append(hour)
            hour += HOUR
        share = interval.value / len(hours)
        for hour in hours:
            hourly[hour] = hourly.get(hour, 0.0) + share
    return hourly


def cumulative_rows(hourly: dict[datetime, float]) -> list[StatisticData]:
    """Statistic rows with running sums, oldest first."""
    rows: list[StatisticData] = []
    total = 0.0
    for start in sorted(hourly):
        total += hourly[start]
        rows.append(StatisticData(start=start, state=round(hourly[start], 9), sum=round(total, 6)))
    return rows


def merge_ranges[T: Ranged](stored: Sequence[T], fresh: Sequence[T]) -> list[T]:
    """Fresh items win; stored ones are kept only where no fresh item overlaps them.

    The portal only shows the last 24 months, so older periods live on from earlier fetches.
    """
    kept = [old for old in stored if not any(old.start <= new.end and new.start <= old.end for new in fresh)]
    return sorted([*kept, *fresh], key=lambda item: item.start)


def fingerprint(items: Iterable[tuple[date, date, float]]) -> dict[str, list[Any]]:
    """What the statistics were built from, to find what changed next time."""
    return {start.isoformat(): [end.isoformat(), round(value, 6)] for start, end, value in items}


def first_change(old: dict[str, list[Any]] | None, new: dict[str, list[Any]]) -> tuple[date | None, bool]:
    """(Earliest start whose data is new or different, whether anything was removed).

    The date is None when nothing changed.
    """
    if old is None:
        return (min(map(date.fromisoformat, new)) if new else None), False
    changed = [start for start, value in new.items() if old.get(start) != value]
    removed = [start for start in old if start not in new]
    starts = [date.fromisoformat(start) for start in changed + removed]
    return (min(starts) if starts else None), bool(removed)


@dataclass(frozen=True, slots=True)
class AccountStatistics:
    """The pair of statistics one account writes."""

    account: str

    @property
    def consumption_id(self) -> str:
        """Gas used, GJ."""
        return f"{DOMAIN}:{self.account}_gas_consumption"

    @property
    def cost_id(self) -> str:
        """What it cost, CAD (whole bills, taxes and basic charge included)."""
        return f"{DOMAIN}:{self.account}_gas_cost"

    def metadata(self) -> tuple[StatisticMetaData, StatisticMetaData]:
        """Metadata for (consumption, cost)."""
        suffix = f" ({self.account[-4:]})"
        consumption: StatisticMetaData = {
            "has_sum": True,
            "mean_type": StatisticMeanType.NONE,
            "name": f"FortisBC gas consumption{suffix}",
            "source": DOMAIN,
            "statistic_id": self.consumption_id,
            "unit_class": "energy",
            "unit_of_measurement": UnitOfEnergy.GIGA_JOULE,
        }
        cost: StatisticMetaData = {
            "has_sum": True,
            "mean_type": StatisticMeanType.NONE,
            "name": f"FortisBC gas cost{suffix}",
            "source": DOMAIN,
            "statistic_id": self.cost_id,
            "unit_class": None,
            "unit_of_measurement": CURRENCY,
        }
        return consumption, cost


async def _has_rows(hass: HomeAssistant, statistic_id: str) -> bool:
    last = await get_instance(hass).async_add_executor_job(get_last_statistics, hass, 1, statistic_id, True, {"sum"})
    return bool(last.get(statistic_id))


async def async_import_statistics(
    hass: HomeAssistant,
    stats: AccountStatistics,
    tz: tzinfo,
    consumption: Sequence[tuple[date, date, float]],
    cost: Sequence[tuple[date, date, float]],
    previous: dict[str, Any] | None,
) -> dict[str, Any]:
    """Write what changed since the fingerprint ``previous``; return the new fingerprint.

    consumption: (first day, last day, GJ) per billing period.
    cost: (first day, last day, total gas charges) per bill.
    Rows are rewritten from the earliest changed period on, with running sums from the first
    period ever recorded (the stored history keeps periods the portal no longer shows). If a
    period disappeared (FortisBC re-cut its billing periods), everything is cleared and rewritten.
    """
    previous = previous or {}
    consumption_meta, cost_meta = stats.metadata()
    result: dict[str, Any] = {}
    for key, metadata, items in (("consumption", consumption_meta, consumption), ("cost", cost_meta, cost)):
        new = fingerprint(items)
        result[key] = new
        statistic_id = metadata["statistic_id"]
        since, removed = first_change(previous.get(key), new)
        if not items:
            continue
        exists = await _has_rows(hass, statistic_id)
        if since is None and exists:
            continue
        rows = cumulative_rows(spread_evenly(day_interval(start, end, value, tz) for start, end, value in items))
        if removed and exists:
            _LOGGER.info("Billing periods changed; rewriting the FortisBC %s statistics", key)
            get_instance(hass).async_clear_statistics([statistic_id])
        elif since is not None and exists:
            cutoff = datetime.combine(since, time.min, tz)
            rows = [row for row in rows if row["start"] >= cutoff]
        _LOGGER.debug("Importing %d hourly %s rows", len(rows), key)
        async_add_external_statistics(hass, metadata, rows)
    return result
