"""Diagnostics for FortisBC: figures and dates only; login and account numbers are redacted."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from .const import CONF_ACCOUNT
from .coordinator import FortisBCConfigEntry

REDACTED = "**REDACTED**"
TO_REDACT = {CONF_USERNAME, CONF_PASSWORD, CONF_ACCOUNT, "account", "unique_id", "title"}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: FortisBCConfigEntry) -> dict[str, Any]:
    """What the integration knows about the account, without identifying details."""
    coordinator = entry.runtime_data
    data = coordinator.data
    return {
        "entry": async_redact_data(entry.as_dict(), TO_REDACT),
        "last_update_success": coordinator.last_update_success,
        "summary": async_redact_data(asdict(data.summary), TO_REDACT) if data else None,
        "periods": [period.as_dict() for period in data.periods] if data else [],
        "bills": [bill.as_dict() for bill in data.bills] if data else [],
        "payments": len(data.payments) if data else 0,
        "interval_rows": data.interval_rows if data else 0,
        "details_updated": data.details_updated.isoformat() if data and data.details_updated else None,
        "statistics": {
            "consumption": f"fortisbc:{REDACTED}_gas_consumption",
            "cost": f"fortisbc:{REDACTED}_gas_cost",
            "fingerprint_periods": {
                key: len(value) for key, value in (coordinator.statistics_fingerprint or {}).items()
            },
        },
    }
