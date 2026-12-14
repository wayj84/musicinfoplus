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
    CONF_YOUTUBE_KEY,
    CONF_MEDIA_PLAYER,
    DEBOUNCE_SECONDS,
    DOMAIN,
    IDLE_STATES,
    VERSION,
)
from .lookup import MusicLookup, SharedCache

_LOGGER = logging.getLogger(__name__)


def playing_key(state: State | None) -> tuple[str, str] | None:
    """(artist, title) if the player is playing something with an artist, else None."""
    if state is None or state.state in IDLE_STATES:
        return None
    attrs = state.attributes
    artist = (attrs.get("media_artist") or attrs.get("media_album_artist") or "").strip()
    title = (attrs.get("media_title") or "").strip()
    if not artist:
        return None
    return artist, title


class MusicInfoCoordinator(DataUpdateCoordinator[dict[str, Any] | None]):
    """Holds the latest info for one media player."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, cache: SharedCache) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=f"{DOMAIN} {entry.title}")
        self.player: str = entry.data[CONF_MEDIA_PLAYER]
        self.clear_when_idle: bool = entry.options.get(CONF_CLEAR_WHEN_IDLE, False)
        self.with_lyrics: bool = entry.options.get(CONF_LYRICS, True)
        self.lookup = MusicLookup(
            async_get_clientsession(hass),
            cache,
            entry.options.get(CONF_LASTFM_KEY),
            entry.options.get(CONF_AUDIODB_KEY),
            entry.options.get(CONF_YOUTUBE_KEY),
        )
        self._latest: tuple[str, str] | None = None  # last track the player reported
        self._scheduled: tuple[str, str] | None = None  # track the pending lookup is for
        self._shown: tuple[str, str] | None = None  # track the entities currently show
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
        _LOGGER.debug("%s: new track %s - %s", self.player, *key)
        self._cancel()
        self._scheduled = key
        self._cancel_timer = async_call_later(self.hass, DEBOUNCE_SECONDS, self._async_run)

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
        artist, title = key
        started = time.monotonic()
        attrs = (self.hass.states.get(self.player) or State(self.player, "unknown")).attributes
        album = attrs.get("media_album_name")
        duration = attrs.get("media_duration")

        @callback
        def publish(info: dict[str, Any], final: bool) -> None:
            if key != self._latest:
                _LOGGER.debug("%s: dropped result for %s - %s, track changed", self.player, *key)
                return
            info.update(
                {
                    "media_artist": artist,
                    "media_title": title,
                    "source_entity": self.player,
                    "musicinfoplus_version": VERSION,
                    "complete": final,
                }
            )
            self._shown = key
            _LOGGER.debug(
                "%s: %s info for %s - %s after %.1fs",
                self.player, "full" if final else "first", artist, title, time.monotonic() - started,
            )
            self.async_set_updated_data(info)

        try:
            info = await self.lookup.lookup(
                artist,
                title,
                lambda partial: publish(partial, False),
                album=album,
                duration=duration if isinstance(duration, (int, float)) else None,
                with_lyrics=self.with_lyrics,
            )
        except Exception:  # noqa: BLE001 - never let a bad lookup kill the listener
            _LOGGER.exception("MusicInfoPlus lookup failed for %s - %s", artist, title)
            return
        publish(info, True)

    async def async_refresh_now(self, clear_cache: bool = False) -> None:
        """Look the current track up again (used by the refresh service)."""
        if clear_cache:
            self.lookup._cache.clear()  # noqa: SLF001
        self._shown = None
        self._cancel()
        self._evaluate(self.hass.states.get(self.player))
