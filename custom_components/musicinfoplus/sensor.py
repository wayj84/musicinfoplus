"""Text sensors: artist, genre, bio, track info, similar artists, origin."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass, field
import re
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.util import dt as dt_util

from .coordinator import MusicInfoCoordinator
from .entity import MusicInfoEntity
from .media import KINDS

MAX_STATE = 255  # Home Assistant's limit for a state


def short(text: Any, limit: int = MAX_STATE) -> str | None:
    """Fit text into a state, cutting at the end of a sentence or word where possible."""
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    if not t:
        return None
    if len(t) <= limit:
        return t
    cut = t[: limit - 1]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if end > limit * 0.5:
        return cut[: end + 1]
    return cut[: cut.rfind(" ")].rstrip(",;:") + "…"


def first(lst: list | None) -> Any:
    return lst[0] if lst else None


# Big attributes are kept off the recorder so the database doesn't grow.
BIG = frozenset(
    {
        "bio", "text", "artist_photos", "photos", "similar_artists", "artists", "track_description",
        "description", "synced", "lines", "previous_line", "next_line",
    }
)


def lyrics_state(d: dict[str, Any]) -> str | None:
    if d.get("media_kind", "music") != "music":
        return None
    if d.get("lyrics_instrumental"):
        return "instrumental"
    if d.get("lyrics_lines"):
        return "synced"
    if d.get("lyrics"):
        return "plain"
    return "not_found"


@dataclass(frozen=True, kw_only=True)
class MusicInfoSensorDescription(SensorEntityDescription):
    value_fn: Callable[[dict[str, Any]], Any]
    attrs_fn: Callable[[dict[str, Any]], dict[str, Any]] = field(default=lambda d: {})


SENSORS: tuple[MusicInfoSensorDescription, ...] = (
    MusicInfoSensorDescription(
        key="media_type",
        icon="mdi:multimedia",
        device_class=SensorDeviceClass.ENUM,
        options=KINDS,
        value_fn=lambda d: d.get("media_kind") or "music",
        attrs_fn=lambda d: {"app": d.get("app") or None},
    ),
    MusicInfoSensorDescription(
        key="artist",
        icon="mdi:account-music",
        value_fn=lambda d: d.get("artist"),
        # Everything except lyrics, so one entity can drive a whole card or template.
        attrs_fn=lambda d: {k: v for k, v in d.items() if not k.startswith("lyrics")},
    ),
    MusicInfoSensorDescription(
        key="genre",
        icon="mdi:tag-music",
        value_fn=lambda d: first(d.get("track_genres")) or first(d.get("genres")),
        attrs_fn=lambda d: {
            "genres": d.get("genres", []),
            "track_genres": d.get("track_genres", []),
            "all_genres": list(dict.fromkeys([*d.get("track_genres", []), *d.get("genres", [])])),
            "mood": d.get("track_mood") or d.get("mood") or None,
        },
    ),
    MusicInfoSensorDescription(
        key="bio",
        icon="mdi:card-text",
        value_fn=lambda d: short(d.get("bio")),
        attrs_fn=lambda d: {
            "text": d.get("bio", ""),
            "summary": short(d.get("bio"), 600),
            "source": d.get("bio_source") or None,
            "url": d.get("bio_url") or d.get("wikipedia_url") or d.get("lastfm_url") or None,
        },
    ),
    MusicInfoSensorDescription(
        key="track_info",
        icon="mdi:music-box",
        value_fn=lambda d: d.get("track"),
        attrs_fn=lambda d: {
            "album": d.get("album") or None,
            "genres": d.get("track_genres", []),
            "mood": d.get("track_mood") or None,
            "theme": d.get("track_theme") or None,
            "description": d.get("track_description", ""),
            "listeners": d.get("track_listeners") or None,
            "playcount": d.get("track_playcount") or None,
            "url": d.get("track_lastfm_url") or None,
            "media_kind": d.get("media_kind") or "music",
            "season": d.get("season"),
            "episode": d.get("episode"),
            "air_date": d.get("air_date") or None,
            "runtime": d.get("runtime"),
            "rating": d.get("rating"),
            "tagline": d.get("tagline") or None,
            "views": d.get("views"),
        },
    ),
    MusicInfoSensorDescription(
        key="similar_artists",
        icon="mdi:account-multiple",
        value_fn=lambda d: short(", ".join(s["name"] for s in d.get("similar_artists", []))),
        attrs_fn=lambda d: {
            "artists": d.get("similar_artists", []),
            "names": [s["name"] for s in d.get("similar_artists", [])],
        },
    ),
    MusicInfoSensorDescription(
        key="lyrics",
        icon="mdi:script-text",
        device_class=SensorDeviceClass.ENUM,
        options=["synced", "plain", "instrumental", "not_found"],
        value_fn=lyrics_state,
        attrs_fn=lambda d: {
            "text": d.get("lyrics", ""),
            "synced": d.get("lyrics_synced", ""),
            "lines": d.get("lyrics_lines", []),
            "source": "LRCLIB" if d.get("lyrics_found") else None,
        },
    ),
    MusicInfoSensorDescription(
        key="music_video",
        icon="mdi:youtube",
        # The video if one was found, otherwise a YouTube search for it
        value_fn=lambda d: d.get("music_video_url") or d.get("music_video_search_url") or None,
        attrs_fn=lambda d: {
            "found": bool(d.get("music_video_id")),
            "video_id": d.get("music_video_id") or None,
            "url": d.get("music_video_url") or None,
            "embed_url": d.get("music_video_embed_url") or None,
            "thumbnail": d.get("music_video_thumbnail") or None,
            "title": d.get("music_video_title") or None,
            "channel": d.get("music_video_channel") or None,
            "source": d.get("music_video_source") or None,
            "search_url": d.get("music_video_search_url") or None,
        },
    ),
    MusicInfoSensorDescription(
        key="origin",
        icon="mdi:map-marker",
        value_fn=lambda d: d.get("country") or None,
        attrs_fn=lambda d: {
            "formed": d.get("formed") or None,
            "ended": d.get("ended") or None,
            "label": d.get("label") or None,
            "website": d.get("website") or None,
            "wikipedia_url": d.get("wikipedia_url") or None,
            "lastfm_url": d.get("lastfm_url") or None,
            "listeners": d.get("listeners") or None,
            "cast": d.get("cast") or None,
            "director": d.get("director") or None,
            "imdb_url": d.get("imdb_url") or None,
            "tmdb_url": d.get("tmdb_url") or None,
            "tvmaze_url": d.get("tvmaze_url") or None,
            "apple_podcasts_url": d.get("apple_podcasts_url") or None,
            "feed_url": d.get("feed_url") or None,
        },
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: MusicInfoCoordinator = entry.runtime_data
    entities: list[SensorEntity] = [MusicInfoSensor(coordinator, d) for d in SENSORS]
    if coordinator.with_lyrics:
        entities.append(LyricsLineSensor(coordinator))
    async_add_entities(entities)


class MusicInfoSensor(MusicInfoEntity, SensorEntity):
    entity_description: MusicInfoSensorDescription
    _unrecorded_attributes = BIG

    def __init__(self, coordinator: MusicInfoCoordinator, description: MusicInfoSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        if not self.coordinator.data:
            return None
        return self.entity_description.value_fn(self.info)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not self.coordinator.data:
            return None
        return self.entity_description.attrs_fn(self.info)


class LyricsLineSensor(MusicInfoEntity, SensorEntity):
    """The lyric line being sung right now, kept in time with the player."""

    _attr_icon = "mdi:microphone-variant"
    _unrecorded_attributes = BIG

    def __init__(self, coordinator: MusicInfoCoordinator) -> None:
        super().__init__(coordinator, "lyrics_line")
        self._index: int | None = None
        self._position: float | None = None
        self._cancel_timer: Callable[[], None] | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_track_state_change_event(self.hass, [self.coordinator.player], self._on_player_change)
        )
        self.async_on_remove(self._cancel)
        self._sync()

    @callback
    def _cancel(self) -> None:
        if self._cancel_timer:
            self._cancel_timer()
            self._cancel_timer = None

    @callback
    def _on_player_change(self, _event: Event[EventStateChangedData]) -> None:
        self._sync()
        self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._sync()
        super()._handle_coordinator_update()

    def _lines(self) -> list[dict[str, Any]]:
        """Synced lines, but only if they belong to what the player is playing now."""
        d = self.coordinator.data or {}
        state = self.hass.states.get(self.coordinator.player)
        if not d.get("lyrics_lines") or state is None:
            return []
        a = state.attributes
        artist = (a.get("media_artist") or a.get("media_album_artist") or "").strip()
        title = (a.get("media_title") or "").strip()
        if (artist, title) != (d.get("media_artist"), d.get("media_title")):
            return []
        return d["lyrics_lines"]

    @callback
    def _sync(self) -> None:
        """Work out the current line and set a timer for the next one."""
        self._cancel()
        lines = self._lines()
        state = self.hass.states.get(self.coordinator.player)
        if not lines or state is None or state.attributes.get("media_position") is None:
            self._index = None
            self._position = None
            return
        a = state.attributes
        pos = float(a["media_position"])
        playing = state.state == "playing"
        updated = a.get("media_position_updated_at")
        if playing and updated is not None:
            if isinstance(updated, str):
                updated = dt_util.parse_datetime(updated)
            if updated is not None:
                pos += (dt_util.utcnow() - updated).total_seconds()
        self._position = round(pos, 1)
        idx = bisect_right([x["time"] for x in lines], pos) - 1
        self._index = idx if idx >= 0 else None
        nxt = idx + 1
        if playing and nxt < len(lines):
            delay = max(lines[nxt]["time"] - pos, 0.05)
            self._cancel_timer = async_call_later(self.hass, delay + 0.02, self._tick)

    @callback
    def _tick(self, _now) -> None:
        self._cancel_timer = None
        self._sync()
        self.async_write_ha_state()

    @property
    def native_value(self) -> str | None:
        lines = self._lines()
        if self._index is None or not lines:
            return None
        return short(lines[self._index]["text"]) or "♪"

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        lines = self._lines()
        if not lines:
            return None
        i = self._index
        at = lambda j: lines[j]["text"] if j is not None and 0 <= j < len(lines) else None  # noqa: E731
        return {
            "previous_line": at(i - 1) if i is not None else None,
            "next_line": at(i + 1) if i is not None else at(0),
            "line_index": i,
            "line_count": len(lines),
            "position": self._position,
        }
