"""The FortisBC integration: a natural gas account from FortisBC Account Online."""

from __future__ import annotations

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import CONF_ACCOUNT, STORAGE_VERSION
from .coordinator import FortisBCConfigEntry, FortisBCCoordinator, create_client, storage_key

PLATFORMS: list[Platform] = [Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: FortisBCConfigEntry) -> bool:
    """Set up an account."""
    client = create_client(hass, entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD], entry.data.get(CONF_ACCOUNT))
    coordinator = FortisBCCoordinator(hass, entry, client)
    try:
        await coordinator.async_load()
        await coordinator.async_config_entry_first_refresh()
    except BaseException:
        await client.async_close()
        raise
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: FortisBCConfigEntry) -> bool:
    """Unload an account."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.client.async_close()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: FortisBCConfigEntry) -> None:
    """Forget the stored billing history (the statistics stay; delete them in Developer tools)."""
    await Store(hass, STORAGE_VERSION, storage_key(entry.entry_id)).async_remove()
