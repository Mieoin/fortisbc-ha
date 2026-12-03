"""Tests for diagnostics."""

from __future__ import annotations

import json

from homeassistant.core import HomeAssistant

from custom_components.fortisbc.diagnostics import async_get_config_entry_diagnostics

from .conftest import FakeSession, mock_entry


async def test_diagnostics(hass: HomeAssistant, portal: FakeSession) -> None:
    entry = mock_entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await async_get_config_entry_diagnostics(hass, entry)
    text = json.dumps(result, default=str)
    for secret in ("1234567", "user@example.com", "s3cret", "4567"):
        assert secret not in text, secret
    assert result["entry"]["data"] == {
        "username": "**REDACTED**",
        "password": "**REDACTED**",
        "account": "**REDACTED**",
    }
    assert result["summary"]["balance"] == 123.45
    assert len(result["periods"]) == 4
    assert result["bills"][-1]["details"]["total"] == 126.99
    assert result["payments"] == 2
    assert result["details_updated"]
    assert result["statistics"]["fingerprint_periods"] == {"consumption": 4, "cost": 3}

    entry.runtime_data.data = None
    entry.runtime_data.statistics_fingerprint = None
    empty = await async_get_config_entry_diagnostics(hass, entry)
    assert empty["summary"] is None
    assert empty["periods"] == []
    assert empty["details_updated"] is None
    assert empty["statistics"]["fingerprint_periods"] == {}
