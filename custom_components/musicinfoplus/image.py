"""Image entities: artist photo, fanart, logo, and a slideshow of all photos."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

from homeassistant.components.image import ImageEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .const import CONF_SLIDESHOW_INTERVAL, DEFAULT_SLIDESHOW_INTERVAL
from .coordinator import MusicInfoCoordinator
from .entity import MusicInfoEntity

IMAGES: dict[str, Callable[[dict[str, Any]], str]] = {
    "artist_photo": lambda d: d.get("artist_photo") or "",
    "artist_fanart": lambda d: d.get("artist_background") or d.get("artist_photo") or "",
    "artist_logo": lambda d: d.get("artist_logo") or "",
}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: MusicInfoCoordinator = entry.runtime_data
    interval = int(entry.options.get(CONF_SLIDESHOW_INTERVAL, DEFAULT_SLIDESHOW_INTERVAL) or 0)
    entities: list[ImageEntity] = [MusicInfoImage(coordinator, k, fn) for k, fn in IMAGES.items()]
    entities.append(MusicInfoSlideshow(coordinator, max(interval, 3)))
    async_add_entities(entities)


class MusicInfoImage(MusicInfoEntity, ImageEntity):
    """An image whose URL comes from the latest lookup."""

    _attr_content_type = "image/jpeg"

    def __init__(self, coordinator: MusicInfoCoordinator, key: str, url_fn: Callable[[dict[str, Any]], str] | None) -> None:
        MusicInfoEntity.__init__(self, coordinator, key)
        ImageEntity.__init__(self, coordinator.hass)
        self._url_fn = url_fn
        self._url = ""
        self._last_updated = None
        self._set_url(self._current_url())

    # ImageEntity uses cached properties for these; ours change with each track.
    @property
    def image_url(self) -> str | None:
        return self._url or None

    @property
    def image_last_updated(self):  # type: ignore[override]
        return self._last_updated

    @property
    def content_type(self) -> str:  # type: ignore[override]
        return self._attr_content_type

    @property
    def entity_picture(self) -> str | None:
        """Add a version to the address so every card reloads when the picture changes.

        Home Assistant's own address only changes when its token rotates (every few
        minutes), so browsers kept showing the old, cached picture until then.
        """
        base = super().entity_picture
        if not base or not self._last_updated:
            return base
        return f"{base}&v={int(self._last_updated.timestamp() * 1000)}"

    @property
    def available(self) -> bool:
        return super().available and bool(self._url)

    def _current_url(self) -> str:
        return self._url_fn(self.info) if (self._url_fn and self.coordinator.data) else ""

    def _set_url(self, url: str) -> bool:
        if url == self._url:
            return False
        self._url = url
        self._cached_image = None
        self._last_updated = dt_util.utcnow() if url else None
        if url and self.hass is not None and self.entity_id:
            # Download it now, so it's ready the moment a card asks for it.
            self.hass.async_create_background_task(self._async_prefetch(url), f"{self.entity_id} prefetch")
        return True

    async def _async_prefetch(self, url: str) -> None:
        if url != self._url or self._cached_image is not None:
            return
        image = await self._async_load_image_from_url(url)
        if image is not None and url == self._url:
            self._cached_image = image
            self._attr_content_type = image.content_type

    @callback
    def _handle_coordinator_update(self) -> None:
        self._set_url(self._current_url())
        super()._handle_coordinator_update()

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not self._url:
            return None
        return {"url": self._url, "artist": self.info.get("artist")}


class MusicInfoSlideshow(MusicInfoImage):
    """Cycles through every photo found for the artist."""

    def __init__(self, coordinator: MusicInfoCoordinator, interval: int) -> None:
        self._index = 0
        super().__init__(coordinator, "artist_slideshow", None)
        self._interval = timedelta(seconds=interval)

    def _photos(self) -> list[str]:
        return list(self.info.get("artist_photos") or [])

    def _current_url(self) -> str:
        photos = self._photos()
        if not photos:
            return ""
        return photos[self._index % len(photos)]

    @callback
    def _handle_coordinator_update(self) -> None:
        self._index = 0
        super()._handle_coordinator_update()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_track_time_interval(self.hass, self._tick, self._interval))

    @callback
    def _tick(self, _now) -> None:
        if len(self._photos()) < 2:
            return
        self._index += 1
        if self._set_url(self._current_url()):
            self.async_write_ha_state()

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        attrs = super().extra_state_attributes
        if attrs is not None:
            attrs.update({"index": self._index % max(len(self._photos()), 1), "count": len(self._photos())})
        return attrs
