"""Sensors for a FortisBC natural gas account."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorEntityDescription
from homeassistant.const import UnitOfEnergy, UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import PORTAL
from .const import CURRENCY, DOMAIN, NAME
from .coordinator import FortisBCConfigEntry, FortisBCCoordinator, FortisBCData

PER_GJ = f"{CURRENCY}/{UnitOfEnergy.GIGA_JOULE}"
PER_DAY = f"{CURRENCY}/{UnitOfTime.DAYS}"

type Value = float | int | date | None


@dataclass(frozen=True, kw_only=True)
class FortisBCSensorDescription(SensorEntityDescription):
    """A sensor and how to read it from the coordinator's data."""

    value_fn: Callable[[FortisBCData], Value]
    attrs_fn: Callable[[FortisBCData], dict[str, Any]] = lambda _data: {}


def _iso(day: date | None) -> str | None:
    return day.isoformat() if day else None


def _last_bill_attrs(data: FortisBCData) -> dict[str, Any]:
    bill = data.bills[-1] if data.bills else None
    if bill is None:
        return {}
    details = bill.details
    return {
        "period_start": _iso(bill.start),
        "period_end": _iso(bill.end),
        "bill_date": _iso(details.bill_date) if details else None,
        "consumption_gj": details.gj if details else None,
    }


def _due_date(data: FortisBCData) -> date | None:
    if data.summary.last_bill_due:
        return data.summary.last_bill_due
    details = data.latest_details
    return details.due_date if details else None


def _period_attrs(data: FortisBCData) -> dict[str, Any]:
    period = data.last_period
    if period is None:
        return {}
    return {
        "period_start": _iso(period.start),
        "period_end": _iso(period.end),
        "days": period.days,
        "daily_average_gj": round(period.gj / period.days, 3) if period.days else None,
    }


def _reading_attrs(data: FortisBCData) -> dict[str, Any]:
    details = data.latest_details
    if details is None or details.reading is None:
        return {}
    return {
        "reading_date": _iso(details.reading.date),
        "estimated": details.reading.estimated,
        "conversion_factor_gj": details.conversion_factor,
    }


def _rate_attrs(data: FortisBCData) -> dict[str, Any]:
    details = data.latest_details
    if details is None:
        return {}
    return {
        "delivery": details.rate("delivery"),
        "storage_and_transport": details.rate("storage_transport"),
        "cost_of_gas": details.rate("cost_of_gas"),
        "rate_before_taxes": details.variable_rate,
        "gst_percent": details.gst_pct,
        "clean_energy_levy_percent": details.levy_pct,
        "from_bill_ending": _iso(details.end),
    }


def _with_bill(fn: Callable[[Any], Value]) -> Callable[[FortisBCData], Value]:
    """Read a value from the newest bill that was read, if any."""

    def value(data: FortisBCData) -> Value:
        details = data.latest_details
        return fn(details) if details is not None else None

    return value


SENSORS: tuple[FortisBCSensorDescription, ...] = (
    FortisBCSensorDescription(
        key="balance",
        translation_key="balance",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=CURRENCY,
        suggested_display_precision=2,
        value_fn=lambda data: data.summary.balance,
    ),
    FortisBCSensorDescription(
        key="last_bill",
        translation_key="last_bill",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=CURRENCY,
        suggested_display_precision=2,
        value_fn=lambda data: data.summary.last_bill_amount,
        attrs_fn=_last_bill_attrs,
    ),
    FortisBCSensorDescription(
        key="due_date",
        translation_key="due_date",
        device_class=SensorDeviceClass.DATE,
        value_fn=_due_date,
        attrs_fn=lambda data: {"pre_authorized_withdrawal": data.summary.pre_authorized},
    ),
    FortisBCSensorDescription(
        key="next_bill_date",
        translation_key="next_bill_date",
        device_class=SensorDeviceClass.DATE,
        value_fn=lambda data: data.summary.next_bill_date,
    ),
    FortisBCSensorDescription(
        key="last_payment",
        translation_key="last_payment",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=CURRENCY,
        suggested_display_precision=2,
        value_fn=lambda data: data.summary.last_payment_amount,
        attrs_fn=lambda data: {"payment_date": _iso(data.summary.last_payment_date)},
    ),
    FortisBCSensorDescription(
        key="last_period_consumption",
        translation_key="last_period_consumption",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.GIGA_JOULE,
        suggested_display_precision=1,
        value_fn=lambda data: data.last_period.gj if data.last_period else None,
        attrs_fn=_period_attrs,
    ),
    FortisBCSensorDescription(
        key="last_period_temperature",
        translation_key="last_period_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda data: data.last_period.avg_temp if data.last_period else None,
        attrs_fn=_period_attrs,
    ),
    FortisBCSensorDescription(
        key="meter_reading",
        translation_key="meter_reading",
        value_fn=_with_bill(lambda bill: bill.reading.value if bill.reading else None),
        attrs_fn=_reading_attrs,
    ),
    FortisBCSensorDescription(
        key="basic_charge",
        translation_key="basic_charge",
        native_unit_of_measurement=PER_DAY,
        suggested_display_precision=4,
        value_fn=_with_bill(lambda bill: bill.basic_charge_rate),
    ),
    FortisBCSensorDescription(
        key="cost_of_gas",
        translation_key="cost_of_gas",
        native_unit_of_measurement=PER_GJ,
        suggested_display_precision=3,
        value_fn=_with_bill(lambda bill: bill.rate("cost_of_gas")),
    ),
    FortisBCSensorDescription(
        key="variable_rate",
        translation_key="variable_rate",
        native_unit_of_measurement=PER_GJ,
        suggested_display_precision=3,
        value_fn=_with_bill(lambda bill: bill.variable_rate_incl_tax),
        attrs_fn=_rate_attrs,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FortisBCConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the account's sensors."""
    coordinator = entry.runtime_data
    async_add_entities(FortisBCSensor(coordinator, description) for description in SENSORS)


class FortisBCSensor(CoordinatorEntity[FortisBCCoordinator], SensorEntity):
    """A FortisBC account figure."""

    _attr_has_entity_name = True
    entity_description: FortisBCSensorDescription

    def __init__(self, coordinator: FortisBCCoordinator, description: FortisBCSensorDescription) -> None:
        """One sensor of the account's device."""
        super().__init__(coordinator)
        self.entity_description = description
        account = coordinator.config_entry.unique_id or coordinator.config_entry.entry_id
        self._attr_unique_id = f"{account}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, account)},
            name=f"{NAME} natural gas",
            manufacturer=NAME,
            model="Natural gas account",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=PORTAL,
        )

    @property
    def native_value(self) -> Value:
        """The figure."""
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Details for the figure."""
        return self.entity_description.attrs_fn(self.coordinator.data)
