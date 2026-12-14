"""Tests for the coordinator: polling, history pages, bill PDFs, storage and statistics."""

from __future__ import annotations

from datetime import date, timedelta
import logging
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed
from pytest_homeassistant_custom_component.components.recorder.common import async_wait_recording_done

from homeassistant.components.recorder.statistics import get_last_statistics
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from custom_components.fortisbc.coordinator import (
    Bill,
    FortisBCCoordinator,
    FortisBCData,
    create_client,
    storage_key,
)
from custom_components.fortisbc.models import Summary

from .conftest import (
    DOWNLOAD,
    FORM_URL,
    LOGIN_URL,
    PDF_NOV,
    PDF_OCT,
    SUMMARY_URL,
    FakeResponse,
    FakeSession,
    mock_entry,
    other_account_summary,
    page,
    redirect,
    sign_in_routes,
)


async def _setup(hass: HomeAssistant, **data: Any) -> Any:
    entry = mock_entry(**data)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _requests(session: FakeSession, method: str, prefix: str) -> int:
    return sum(1 for m, url, _ in session.calls if m == method and str(url).startswith(prefix))


async def test_first_refresh(hass: HomeAssistant, portal: FakeSession, hass_storage: dict[str, Any]) -> None:
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.LOADED
    coordinator: FortisBCCoordinator = entry.runtime_data
    data: FortisBCData = coordinator.data
    assert data.summary.account == "1234567"
    assert [p.gj for p in data.periods] == [15.0, 4.1, 7.25, 12.8]
    assert [(b.start, b.amount, b.details is not None) for b in data.bills] == [
        (date(2026, 8, 13), 55.1, False),
        (date(2026, 9, 12), 98.76, True),
        (date(2026, 10, 10), 123.45, True),
    ]
    assert data.latest_details is not None
    assert data.latest_details.total == 126.99
    assert data.last_period is not None
    assert data.last_period.gj == 12.8
    assert data.interval_rows == 0
    assert len(data.payments) == 2
    stored = hass_storage[storage_key(entry.entry_id)]["data"]
    assert len(stored["periods"]) == 4
    assert stored["bills"][2]["details"]["total"] == 126.99
    assert stored["statistics"]["consumption"]

    await async_wait_recording_done(hass)
    last = await hass.async_add_executor_job(
        get_last_statistics, hass, 1, "fortisbc:1234567_gas_consumption", True, {"sum"}
    )
    assert last["fortisbc:1234567_gas_consumption"][0]["sum"] == pytest.approx(15.0 + 4.1 + 7.25 + 12.8)
    cost = await hass.async_add_executor_job(get_last_statistics, hass, 1, "fortisbc:1234567_gas_cost", True, {"sum"})
    # The PDF's total where it was read, the history amount where it wasn't
    assert cost["fortisbc:1234567_gas_cost"][0]["sum"] == pytest.approx(55.1 + 126.99 + 126.99)


async def test_quiet_refresh_reads_summary_only(
    hass: HomeAssistant, portal: FakeSession, freezer: FrozenDateTimeFactory
) -> None:
    entry = await _setup(hass)
    calls = len(portal.calls)
    freezer.tick(timedelta(hours=12, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert entry.runtime_data.last_update_success
    assert [(m, str(u)) for m, u, _ in portal.calls[calls:]] == [("GET", SUMMARY_URL)]


async def test_changed_summary_reads_details(hass: HomeAssistant, portal: FakeSession) -> None:
    entry = await _setup(hass)
    pdfs = _requests(portal, "GET", PDF_NOV)
    portal.add("GET", SUMMARY_URL, FakeResponse(200, page("summary.html")._text.replace("$98.76", "$123.45")))
    await entry.runtime_data.async_refresh()
    assert _requests(portal, "POST", "https://accounts.fortisbc.com") > 0
    assert _requests(portal, "GET", PDF_NOV) == pdfs  # bills already read are not fetched again


async def test_weekly_details(hass: HomeAssistant, portal: FakeSession, freezer: FrozenDateTimeFactory) -> None:
    entry = await _setup(hass)
    downloads = _requests(portal, "GET", DOWNLOAD)
    freezer.tick(timedelta(days=7, seconds=1))
    await entry.runtime_data.async_refresh()
    assert _requests(portal, "GET", DOWNLOAD) == downloads + 1


async def test_stored_history_is_reused(hass: HomeAssistant, portal: FakeSession) -> None:
    entry = await _setup(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    pdfs = _requests(portal, "GET", PDF_NOV)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    data = entry.runtime_data.data
    assert [p.gj for p in data.periods] == [15.0, 4.1, 7.25, 12.8]
    assert data.latest_details.total == 126.99
    assert _requests(portal, "GET", PDF_NOV) == pdfs


async def test_auth_failure_starts_reauth(hass: HomeAssistant, session: FakeSession) -> None:
    sign_in_routes(session)
    session.add("GET", SUMMARY_URL, redirect(LOGIN_URL))
    session.add("POST", FORM_URL, page("login_page.html"))
    with patch("custom_components.fortisbc.coordinator.async_create_clientsession", return_value=session):
        entry = mock_entry()
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert [flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()] == ["reauth"]
    assert session.closed


async def test_code_request_starts_reauth(hass: HomeAssistant, session: FakeSession) -> None:
    sign_in_routes(session)
    session.add("GET", SUMMARY_URL, redirect(LOGIN_URL))
    session.add(
        "POST", FORM_URL, FakeResponse(200, "<form action='/v'><input type='text' name='verificationCode'></form>")
    )
    with patch("custom_components.fortisbc.coordinator.async_create_clientsession", return_value=session):
        entry = mock_entry()
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_client_releases_real_session(hass: HomeAssistant, caplog: pytest.LogCaptureFixture) -> None:
    """With HA's own session (not the fake): closing ends it without HA's close() warning."""
    client = create_client(hass, "user@example.com", "s3cret")
    session = client._session
    connector = session.connector
    assert connector is not None
    await client.async_close()
    assert session.closed
    assert not connector.closed  # HA's shared connector stays open for everyone else
    assert "closes the Home Assistant aiohttp session" not in caplog.text


async def test_portal_down_retries(hass: HomeAssistant, session: FakeSession) -> None:
    session.add("GET", SUMMARY_URL, FakeResponse(503, "busy"))
    with patch("custom_components.fortisbc.coordinator.async_create_clientsession", return_value=session):
        entry = mock_entry()
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert session.closed


async def test_bill_problems(hass: HomeAssistant, portal: FakeSession, caplog: pytest.LogCaptureFixture) -> None:
    portal.add("GET", PDF_NOV, FakeResponse(500, "down"))
    portal.add("GET", PDF_OCT, FakeResponse(200, body=b"%PDF-1.4 broken"))
    caplog.set_level(logging.WARNING)
    entry = await _setup(hass)
    assert [b.details for b in entry.runtime_data.data.bills] == [None, None, None]
    assert "Could not fetch the bill for the period ending 2026-11-10" in caplog.text
    assert "Could not read the bill for the period ending 2026-10-09" in caplog.text


async def test_bill_pdf_for_another_period(
    hass: HomeAssistant, portal: FakeSession, caplog: pytest.LogCaptureFixture
) -> None:
    november = next(answers[0] for _, prefix, answers in portal.routes if prefix == PDF_NOV)
    portal.add("GET", PDF_OCT, november)  # the November PDF behind the October link
    entry = await _setup(hass)
    assert entry.runtime_data.data.bills[1].details is None
    assert "shows another billing period" in caplog.text


async def test_interval_data(hass: HomeAssistant, portal: FakeSession, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    header = "Serial No,Register,Date,FromTime,ToTime,Value,Unit,Calorific Value,Profile,\n"
    portal.add("GET", DOWNLOAD, FakeResponse(200, body=(header + "X,1,2027-01-01,00:00,01:00,0.01,GJ,1,H,\n").encode()))
    entry = await _setup(hass)
    assert entry.runtime_data.data.interval_rows == 1
    assert "now offers detailed" in caplog.text
    # The download failing later keeps the last count
    portal.add("GET", DOWNLOAD, FakeResponse(404, "gone"))
    caplog.clear()
    await entry.runtime_data._async_refresh_details()
    assert entry.runtime_data.interval_rows == 1
    assert "now offers detailed" not in caplog.text


async def test_default_account(hass: HomeAssistant, portal: FakeSession) -> None:
    """An entry without an account follows whichever the portal opens."""
    entry = await _setup(hass, account=None)
    assert entry.runtime_data.data.summary.account == "1234567"
    portal.add("GET", SUMMARY_URL, FakeResponse(200, other_account_summary()))
    await entry.runtime_data.async_refresh()
    assert entry.runtime_data.data.summary.account == "7654321"


async def test_signs_in_again(hass: HomeAssistant, portal: FakeSession) -> None:
    sign_in_routes(portal)
    portal.add("GET", SUMMARY_URL, page("summary.html"), redirect(LOGIN_URL), page("summary.html"))
    entry = await _setup(hass)
    await entry.runtime_data.async_refresh()
    assert entry.runtime_data.last_update_success
    assert len(portal.posted(FORM_URL)) == 1


def test_bill_total() -> None:
    assert Bill(date(2026, 1, 1), date(2026, 1, 31), 10.0).total == 10.0
    assert Bill(date(2026, 1, 1), date(2026, 1, 31), None).total is None


def test_data_defaults() -> None:
    data = FortisBCData(Summary())
    assert data.last_period is None
    assert data.latest_details is None
