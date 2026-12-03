"""Tests for the sensors."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.fortisbc.coordinator import FortisBCData
from custom_components.fortisbc.models import Summary
from custom_components.fortisbc.sensor import SENSORS

from .conftest import FakeSession, mock_entry

PREFIX = "sensor.fortisbc_natural_gas_"


async def test_sensors(hass: HomeAssistant, portal: FakeSession) -> None:
    entry = mock_entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    def state(name: str) -> tuple[str, dict]:
        item = hass.states.get(PREFIX + name)
        assert item is not None, name
        return item.state, dict(item.attributes)

    value, attrs = state("balance_owing")
    assert (value, attrs["unit_of_measurement"], attrs["device_class"]) == ("123.45", "CAD", "monetary")
    value, attrs = state("last_bill")
    assert value == "123.45"
    assert attrs["period_start"] == "2026-10-10"
    assert attrs["bill_date"] == "2026-11-10"
    assert attrs["consumption_gj"] == 12.8
    value, attrs = state("bill_due_date")
    assert (value, attrs["pre_authorized_withdrawal"]) == ("2026-12-02", True)
    assert state("next_bill_date")[0] == "2026-12-09"
    value, attrs = state("last_payment")
    assert (value, attrs["payment_date"]) == ("98.76", "2026-11-02")
    value, attrs = state("last_billing_period_usage")
    assert (value, attrs["unit_of_measurement"]) == ("12.8", "GJ")
    assert attrs["days"] == 32
    assert attrs["daily_average_gj"] == 0.4
    # The fixture's last period has no temperature
    assert state("last_billing_period_average_temperature")[0] == "unknown"
    value, attrs = state("meter_reading")
    assert value == "2108"
    assert attrs == {
        "friendly_name": "FortisBC natural gas Meter reading",
        "reading_date": "2026-11-10",
        "estimated": False,
        "conversion_factor_gj": 0.1185,
    }
    value, attrs = state("basic_charge")
    assert (value, attrs["unit_of_measurement"]) == ("0.4216", "CAD/d")
    value, attrs = state("cost_of_gas")
    assert (value, attrs["unit_of_measurement"]) == ("1.2", "CAD/GJ")
    value, attrs = state("variable_rate_incl_gst")
    assert value == str(round(8.7 * 1.054, 4))
    assert attrs["unit_of_measurement"] == "CAD/GJ"
    assert attrs["storage_and_transport"] == 2.5
    assert attrs["rate_before_taxes"] == 8.7
    assert attrs["gst_percent"] == 5.0
    assert attrs["clean_energy_levy_percent"] == 0.4
    assert attrs["from_bill_ending"] == "2026-11-10"

    entity = er.async_get(hass).async_get(PREFIX + "balance_owing")
    assert entity.unique_id == "1234567_balance"
    device = dr.async_get(hass).async_get(entity.device_id)
    assert device.name == "FortisBC natural gas"
    assert device.identifiers == {("fortisbc", "1234567")}


def test_values_without_data() -> None:
    data = FortisBCData(Summary())
    for description in SENSORS:
        assert description.value_fn(data) is None, description.key
        attrs = description.attrs_fn(data)
        assert all(value is None for value in attrs.values()), description.key
