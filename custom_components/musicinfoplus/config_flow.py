"""UI setup for MusicInfoPlus."""

from __future__ import annotations

from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    EntitySelector,
    EntitySelectorConfig,
    TextSelector,
)

from .const import (
    CONF_AUDIODB_KEY,
    CONF_CLEAR_WHEN_IDLE,
    CONF_LASTFM_KEY,
    CONF_LYRICS,
    CONF_WAIT,
    DEFAULT_WAIT,
    CONF_TMDB_KEY,
    CONF_YOUTUBE_KEY,
    CONF_MEDIA_PLAYER,
    DEFAULT_AUDIODB_KEY,
    DOMAIN,
)
from .lookup import MusicLookup, SharedCache
from .media import MediaLookup

OPTIONS_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_LASTFM_KEY, default=""): TextSelector(),
        vol.Optional(CONF_AUDIODB_KEY, default=DEFAULT_AUDIODB_KEY): TextSelector(),
        vol.Optional(CONF_YOUTUBE_KEY, default=""): TextSelector(),
        vol.Optional(CONF_TMDB_KEY, default=""): TextSelector(),
        vol.Optional(CONF_LYRICS, default=True): BooleanSelector(),
        vol.Optional(CONF_WAIT, default=DEFAULT_WAIT): NumberSelector(
            NumberSelectorConfig(min=0, max=5, step=0.1, unit_of_measurement="s", mode=NumberSelectorMode.BOX)
        ),
        vol.Optional(CONF_CLEAR_WHEN_IDLE, default=False): BooleanSelector(),
    }
)


async def _validate(hass, options: dict[str, Any]) -> dict[str, str]:
    """Check the Last.fm key if one was given."""
    lookup = MusicLookup(
        async_get_clientsession(hass),
        SharedCache(hass),
        options.get(CONF_LASTFM_KEY),
        None,
        options.get(CONF_YOUTUBE_KEY),
    )
    try:
        if not await lookup.check_lastfm_key():
            return {CONF_LASTFM_KEY: "invalid_lastfm_key"}
        if not await lookup.check_youtube_key():
            return {CONF_YOUTUBE_KEY: "invalid_youtube_key"}
        if not await MediaLookup(lookup, options.get(CONF_TMDB_KEY), None).check_tmdb_key():
            return {CONF_TMDB_KEY: "invalid_tmdb_key"}
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return {"base": "cannot_connect"}
    return {}


def _clean(options: dict[str, Any]) -> dict[str, Any]:
    out = dict(options)
    out[CONF_LASTFM_KEY] = (out.get(CONF_LASTFM_KEY) or "").strip()
    out[CONF_YOUTUBE_KEY] = (out.get(CONF_YOUTUBE_KEY) or "").strip()
    out[CONF_TMDB_KEY] = (out.get(CONF_TMDB_KEY) or "").strip()
    out[CONF_AUDIODB_KEY] = (out.get(CONF_AUDIODB_KEY) or "").strip() or DEFAULT_AUDIODB_KEY
    out.pop("slideshow_interval", None)  # option removed in 1.2.0
    out[CONF_WAIT] = float(out.get(CONF_WAIT, DEFAULT_WAIT))
    return out


class MusicInfoPlusConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            player = user_input[CONF_MEDIA_PLAYER]
            await self.async_set_unique_id(player)
            self._abort_if_unique_id_configured()
            options = _clean({k: v for k, v in user_input.items() if k != CONF_MEDIA_PLAYER})
            errors = await _validate(self.hass, options)
            if not errors:
                state = self.hass.states.get(player)
                name = state.name if state else player
                return self.async_create_entry(
                    title=f"MusicInfoPlus {name}", data={CONF_MEDIA_PLAYER: player}, options=options
                )

        schema = vol.Schema(
            {vol.Required(CONF_MEDIA_PLAYER): EntitySelector(EntitySelectorConfig(domain="media_player"))}
        ).extend(OPTIONS_SCHEMA.schema)
        return self.async_show_form(
            step_id="user", data_schema=self.add_suggested_values_to_schema(schema, user_input or {}), errors=errors
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return MusicInfoPlusOptionsFlow()


class MusicInfoPlusOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            options = _clean(user_input)
            errors = await _validate(self.hass, options)
            if not errors:
                return self.async_create_entry(data=options)
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(OPTIONS_SCHEMA, user_input or dict(self.config_entry.options)),
            errors=errors,
        )
