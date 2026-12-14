"""MusicInfoPlus: genre, bio, photos and more for whatever a media player is playing."""

from __future__ import annotations

from pathlib import Path

import voluptuous as vol

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, FRONTEND_URL, VERSION
from .coordinator import MusicInfoCoordinator
from .lookup import SharedCache

PLATFORMS = [Platform.SENSOR, Platform.IMAGE]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type MusicInfoConfigEntry = ConfigEntry[MusicInfoCoordinator]

SERVICE_REFRESH = "refresh"
REFRESH_SCHEMA = vol.Schema({vol.Optional("clear_cache", default=False): cv.boolean})


async def async_setup(hass: HomeAssistant, config: ConfigType) -> None | bool:
    """Set up the shared cache, the card, and the refresh action."""
    cache = SharedCache(hass)
    await cache.async_load()
    hass.data[DOMAIN] = {"cache": cache}

    # Serve the dashboard card from the integration, so no separate install is needed.
    await hass.http.async_register_static_paths(
        [StaticPathConfig(FRONTEND_URL, str(Path(__file__).parent / "frontend" / "musicinfoplus.js"), True)]
    )
    add_extra_js_url(hass, f"{FRONTEND_URL}?v={VERSION}")

    async def refresh(call: ServiceCall) -> None:
        clear = call.data["clear_cache"]
        if clear:
            cache.clear()
        for entry in hass.config_entries.async_loaded_entries(DOMAIN):
            await entry.runtime_data.async_refresh_now()

    hass.services.async_register(DOMAIN, SERVICE_REFRESH, refresh, schema=REFRESH_SCHEMA)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: MusicInfoConfigEntry) -> bool:
    coordinator = MusicInfoCoordinator(hass, entry, hass.data[DOMAIN]["cache"])
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(coordinator.async_start())
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def _async_reload(hass: HomeAssistant, entry: MusicInfoConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: MusicInfoConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
