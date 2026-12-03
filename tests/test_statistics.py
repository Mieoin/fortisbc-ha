"""Tests for the Energy dashboard statistics."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from pytest_homeassistant_custom_component.components.recorder.common import async_wait_recording_done

from homeassistant.components.recorder import Recorder
from homeassistant.components.recorder.statistics import (
    get_last_statistics,
    list_statistic_ids,
    statistics_during_period,
)
from homeassistant.core import HomeAssistant

from custom_components.fortisbc.models import UsagePeriod
from custom_components.fortisbc.statistics import (
    AccountStatistics,
    Interval,
    async_import_statistics,
    cumulative_rows,
    day_interval,
    fingerprint,
    first_change,
    merge_ranges,
    spread_evenly,
)

TZ = ZoneInfo("America/Vancouver")
STATS = AccountStatistics("1234567")


def test_day_interval() -> None:
    interval = day_interval(date(2026, 10, 10), date(2026, 10, 11), 2.0, TZ)
    assert interval.start == datetime(2026, 10, 10, tzinfo=TZ)
    assert interval.end == datetime(2026, 10, 12, tzinfo=TZ)
    assert interval.value == 2.0


def test_spread_evenly() -> None:
    hourly = spread_evenly([day_interval(date(2026, 10, 10), date(2026, 10, 11), 4.8, TZ)])
    assert len(hourly) == 48
    assert all(abs(value - 0.1) < 1e-12 for value in hourly.values())
    assert min(hourly) == datetime(2026, 10, 10, 7, tzinfo=UTC)  # local midnight, UTC-7
    # Overlaps add up; partial hours count whole; empty intervals are skipped
    start = datetime(2026, 1, 1, 0, 30, tzinfo=UTC)
    hourly = spread_evenly(
        [
            Interval(start, start + timedelta(hours=1), 1.0),
            Interval(start, start + timedelta(minutes=10), 1.0),
            Interval(start, start, 5.0),
        ]
    )
    assert hourly == {datetime(2026, 1, 1, 0, tzinfo=UTC): 1.5, datetime(2026, 1, 1, 1, tzinfo=UTC): 0.5}


def test_cumulative_rows() -> None:
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    rows = cumulative_rows({t0 + timedelta(hours=1): 2.0, t0: 1.0})
    assert [(row["start"], row["state"], row["sum"]) for row in rows] == [
        (t0, 1.0, 1.0),
        (t0 + timedelta(hours=1), 2.0, 3.0),
    ]


def _period(start: str, end: str, gj: float = 1.0) -> UsagePeriod:
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    return UsagePeriod(first, last, (last - first).days + 1, gj)


def test_merge_ranges() -> None:
    a, b, c = (
        _period("2026-01-01", "2026-01-31"),
        _period("2026-02-01", "2026-02-28"),
        _period("2026-03-01", "2026-03-31"),
    )
    b2 = _period("2026-02-01", "2026-02-28", 9.0)
    assert merge_ranges([a, b], [b2, c]) == [a, b2, c]
    recut = _period("2026-01-15", "2026-02-10")
    assert merge_ranges([a, b, c], [recut]) == [recut, c]


def test_first_change() -> None:
    old = fingerprint([(date(2026, 1, 1), date(2026, 1, 31), 1.0), (date(2026, 2, 1), date(2026, 2, 28), 2.0)])
    assert first_change(None, old) == (date(2026, 1, 1), False)
    assert first_change(None, {}) == (None, False)
    assert first_change(old, dict(old)) == (None, False)
    changed = {**old, "2026-02-01": ["2026-02-28", 2.5]}
    assert first_change(old, changed) == (date(2026, 2, 1), False)
    added = {**old, "2026-03-01": ["2026-03-31", 1.0]}
    assert first_change(old, added) == (date(2026, 3, 1), False)
    removed = {"2026-02-01": ["2026-02-28", 2.0]}
    assert first_change(old, removed) == (date(2026, 1, 1), True)


def test_account_statistics() -> None:
    consumption, cost = STATS.metadata()
    assert STATS.consumption_id == consumption["statistic_id"] == "fortisbc:1234567_gas_consumption"
    assert STATS.cost_id == cost["statistic_id"] == "fortisbc:1234567_gas_cost"
    assert consumption["unit_of_measurement"] == "GJ"
    assert consumption["unit_class"] == "energy"
    assert cost["unit_of_measurement"] == "CAD"
    assert cost["unit_class"] is None
    assert consumption["name"] == "FortisBC gas consumption (4567)"


CONSUMPTION = [
    (date(2026, 9, 12), date(2026, 10, 9), 6.72),
    (date(2026, 10, 10), date(2026, 11, 10), 13.824),
]
COST = [(date(2026, 10, 10), date(2026, 11, 10), 195.84)]


def _rows(hass: HomeAssistant, statistic_id: str) -> list[dict[str, Any]]:
    return statistics_during_period(
        hass, datetime(2026, 1, 1, tzinfo=UTC), None, {statistic_id}, "hour", None, {"state", "sum"}
    ).get(statistic_id, [])


async def test_import_end_to_end(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """Rows reach the recorder with the right metadata and sums; nothing is rewritten when unchanged."""
    fp = await async_import_statistics(hass, STATS, TZ, CONSUMPTION, COST, None)
    await async_wait_recording_done(hass)
    rows = await recorder_mock.async_add_executor_job(_rows, hass, STATS.consumption_id)
    assert len(rows) == (28 + 32) * 24
    assert rows[0]["start"] == datetime(2026, 9, 12, 7, tzinfo=UTC).timestamp()
    assert rows[-1]["sum"] == pytest.approx(6.72 + 13.824)
    assert rows[0]["state"] == pytest.approx(6.72 / (28 * 24))
    cost_rows = await recorder_mock.async_add_executor_job(_rows, hass, STATS.cost_id)
    assert len(cost_rows) == 32 * 24
    assert cost_rows[-1]["sum"] == pytest.approx(195.84)
    ids = await recorder_mock.async_add_executor_job(list_statistic_ids, hass)
    by_id = {item["statistic_id"]: item for item in ids}
    assert by_id[STATS.consumption_id]["statistics_unit_of_measurement"] == "GJ"
    assert by_id[STATS.consumption_id]["unit_class"] == "energy"
    assert by_id[STATS.cost_id]["statistics_unit_of_measurement"] == "CAD"
    assert fp == {"consumption": fingerprint(CONSUMPTION), "cost": fingerprint(COST)}

    with patch("custom_components.fortisbc.statistics.async_add_external_statistics") as add:
        assert await async_import_statistics(hass, STATS, TZ, CONSUMPTION, COST, fp) == fp
    add.assert_not_called()

    # A corrected last period: only its hours are rewritten, sums carry on from the first period
    corrected = [CONSUMPTION[0], (date(2026, 10, 10), date(2026, 11, 10), 14.0)]
    with patch("custom_components.fortisbc.statistics.async_add_external_statistics") as add:
        await async_import_statistics(hass, STATS, TZ, corrected, COST, fp)
    (_, meta, written), _ = add.call_args_list[0]
    assert meta["statistic_id"] == STATS.consumption_id
    assert len(written) == 32 * 24
    assert written[0]["start"] == datetime(2026, 10, 10, 7, tzinfo=UTC)
    assert written[-1]["sum"] == pytest.approx(6.72 + 14.0)
    assert add.call_count == 1  # cost unchanged


async def test_import_rewrites_after_recut(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    fp = await async_import_statistics(hass, STATS, TZ, CONSUMPTION, [], None)
    await async_wait_recording_done(hass)
    recut = [(date(2026, 9, 12), date(2026, 11, 10), 20.0)]
    fp = await async_import_statistics(hass, STATS, TZ, recut, [], fp)
    await async_wait_recording_done(hass)
    rows = await recorder_mock.async_add_executor_job(_rows, hass, STATS.consumption_id)
    assert len(rows) == 60 * 24
    assert rows[-1]["sum"] == pytest.approx(20.0)
    assert fp["consumption"] == fingerprint(recut)
    assert fp["cost"] == {}


async def test_import_after_statistics_deleted(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """Unchanged data, but the statistics were deleted: everything is written again."""
    fp = fingerprint(CONSUMPTION)
    await async_import_statistics(hass, STATS, TZ, CONSUMPTION, [], {"consumption": fp})
    await async_wait_recording_done(hass)
    last = await recorder_mock.async_add_executor_job(get_last_statistics, hass, 1, STATS.consumption_id, True, {"sum"})
    assert last[STATS.consumption_id][0]["sum"] == pytest.approx(6.72 + 13.824)


async def test_new_period_on_empty_statistics(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """A change while nothing is recorded yet writes every row, not just the changed ones."""
    old = {"consumption": fingerprint(CONSUMPTION[:1])}
    await async_import_statistics(hass, STATS, TZ, CONSUMPTION, [], old)
    await async_wait_recording_done(hass)
    rows = await recorder_mock.async_add_executor_job(_rows, hass, STATS.consumption_id)
    assert len(rows) == (28 + 32) * 24
