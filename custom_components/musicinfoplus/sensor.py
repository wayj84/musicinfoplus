"""Text sensors: artist, genre, bio, track info, similar artists, origin."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import re
from typing import Any

from homeassistant.components.sensor import SensorEntity, SensorEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import MusicInfoCoordinator
from .entity import MusicInfoEntity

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
    {"bio", "text", "artist_photos", "photos", "similar_artists", "artists", "track_description", "description"}
)


@dataclass(frozen=True, kw_only=True)
class MusicInfoSensorDescription(SensorEntityDescription):
    value_fn: Callable[[dict[str, Any]], Any]
    attrs_fn: Callable[[dict[str, Any]], dict[str, Any]] = field(default=lambda d: {})


SENSORS: tuple[MusicInfoSensorDescription, ...] = (
    MusicInfoSensorDescription(
        key="artist",
        icon="mdi:account-music",
        value_fn=lambda d: d.get("artist"),
        # Everything, so one entity can drive a whole card or template.
        attrs_fn=lambda d: dict(d),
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
        },
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: MusicInfoCoordinator = entry.runtime_data
    async_add_entities(MusicInfoSensor(coordinator, d) for d in SENSORS)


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
