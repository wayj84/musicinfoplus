"""Watches a media player and looks up info for whatever it's playing."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
import logging
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, State, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import (
    CONF_AUDIODB_KEY,
    CONF_CLEAR_WHEN_IDLE,
    CONF_LASTFM_KEY,
    CONF_LYRICS,
    CONF_TMDB_KEY,
    CONF_YOUTUBE_KEY,
    CONF_MEDIA_PLAYER,
    CONF_WAIT,
    DEFAULT_WAIT,
    DOMAIN,
    IDLE_STATES,
    VERSION,
)
from .lookup import MusicLookup, SharedCache
from .media import MediaKey, MediaLookup, blank, detect

_LOGGER = logging.getLogger(__name__)


def playing_key(state: State | None) -> MediaKey | None:
    """What the player is playing, or None if there's nothing to look up."""
    return detect(state)


class MusicInfoCoordinator(DataUpdateCoordinator[dict[str, Any] | None]):
    """Holds the latest info for one media player."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, cache: SharedCache) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=f"{DOMAIN} {entry.title}")
        self.player: str = entry.data[CONF_MEDIA_PLAYER]
        self.clear_when_idle: bool = entry.options.get(CONF_CLEAR_WHEN_IDLE, False)
        self.with_lyrics: bool = entry.options.get(CONF_LYRICS, True)
        self.wait: float = float(entry.options.get(CONF_WAIT, DEFAULT_WAIT))
        self.lookup = MusicLookup(
            async_get_clientsession(hass),
            cache,
            entry.options.get(CONF_LASTFM_KEY),
            entry.options.get(CONF_AUDIODB_KEY),
            entry.options.get(CONF_YOUTUBE_KEY),
        )
        self.media = MediaLookup(self.lookup, entry.options.get(CONF_TMDB_KEY), hass.config.country)
        self._latest: MediaKey | None = None  # last thing the player reported
        self._scheduled: MediaKey | None = None  # what the pending lookup is for
        self._shown: MediaKey | None = None  # what the entities currently show
        self._cancel_timer: Callable[[], None] | None = None
        self.data = None

    async def _async_update_data(self) -> dict[str, Any] | None:
        # Nothing to poll; updates are pushed when the player changes track.
        return self.data

    @callback
    def async_start(self) -> Callable[[], None]:
        unsub = async_track_state_change_event(self.hass, [self.player], self._on_player_change)
        self._evaluate(self.hass.states.get(self.player))

        @callback
        def stop() -> None:
            unsub()
            self._cancel()

        return stop

    @callback
    def _on_player_change(self, event: Event[EventStateChangedData]) -> None:
        self._evaluate(event.data["new_state"])

    @callback
    def _evaluate(self, state: State | None) -> None:
        key = playing_key(state)
        if key is None:
            # Paused/idle. Any lookup already waiting still finishes, because many
            # players flick to idle for a moment while changing track.
            if self.clear_when_idle and (self._shown is not None or self._latest is not None):
                self._cancel()
                self._latest = None
                self._shown = None
                self.async_set_updated_data(None)
            return
        self._latest = key
        if key == self._shown and self._cancel_timer is None:
            return  # already showing this track
        if key == self._scheduled and self._cancel_timer is not None:
            return  # already waiting to look this one up
        _LOGGER.debug("%s: now playing %s", self.player, key)
        self._cancel()
        self._scheduled = key
        self._cancel_timer = async_call_later(self.hass, self.wait, self._async_run)

    @callback
    def _cancel(self) -> None:
        if self._cancel_timer:
            self._cancel_timer()
            self._cancel_timer = None

    async def _async_run(self, _now: datetime) -> None:
        self._cancel_timer = None
        key = self._scheduled
        if key is None:
            return
        started = time.monotonic()

        @callback
        def publish(info: dict[str, Any], final: bool) -> None:
            if key != self._latest:
                _LOGGER.debug("%s: dropped result for %s, it changed", self.player, key.title)
                return
            data = {**blank(info.get("media_kind") or key.kind), **info}
            data.update(
                {
                    "media_artist": key.artist,
                    "media_title": key.raw_title or key.title,
                    "app": key.app,
                    "source_entity": self.player,
                    "musicinfoplus_version": VERSION,
                    "complete": final,
                }
            )
            self._shown = key
            _LOGGER.debug(
                "%s: %s %s info for %s after %.1fs",
                self.player, "full" if final else "first", data["media_kind"], key.title, time.monotonic() - started,
            )
            self.async_set_updated_data(data)

        partial = lambda p: publish(p, False)  # noqa: E731
        music_kwargs = {
            "album": key.album or None,
            "duration": key.duration,
            "with_lyrics": self.with_lyrics,
        }
        try:
            if key.kind == "music":
                info = await self.lookup.lookup(key.artist, key.title, partial, **music_kwargs)
                info["media_kind"] = "music"
            else:
                info = await self.media.lookup(key, partial, **music_kwargs)
        except Exception:  # noqa: BLE001 - never let a bad lookup kill the listener
            _LOGGER.exception("MusicInfoPlus lookup failed for %s", key)
            return
        publish(info, True)

    async def async_refresh_now(self, clear_cache: bool = False) -> None:
        """Look the current track up again (used by the refresh service)."""
        if clear_cache:
            self.lookup._cache.clear()  # noqa: SLF001
        self._shown = None
        self._cancel()
        self._evaluate(self.hass.states.get(self.player))
