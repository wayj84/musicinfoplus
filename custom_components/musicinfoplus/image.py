"""Image entities: artist photo, fanart, logo, four extra photos and the music video thumbnail."""

from __future__ import annotations

import asyncio

from collections.abc import Callable
from typing import Any

from homeassistant.components.image import ImageEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import MusicInfoCoordinator
from .entity import MusicInfoEntity

def extra_photos(d: dict[str, Any]) -> list[str]:
    """Photos not already used as the main photo or fanart."""
    used = {d.get("artist_photo"), d.get("artist_background")}
    return [p for p in d.get("artist_photos") or [] if p not in used]


def _extra(n: int) -> Callable[[dict[str, Any]], str]:
    return lambda d: (extra_photos(d) + [""] * 4)[n]


IMAGES: dict[str, Callable[[dict[str, Any]], str]] = {
    "artist_photo": lambda d: d.get("artist_photo") or "",
    "artist_fanart": lambda d: d.get("artist_background") or d.get("artist_photo") or "",
    "artist_logo": lambda d: d.get("artist_logo") or "",
    **{f"artist_image_{n + 1}": _extra(n) for n in range(4)},
    "music_video_thumbnail": lambda d: d.get("music_video_thumbnail") or "",
}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: MusicInfoCoordinator = entry.runtime_data
    # The slideshow image was replaced by four extra images in 1.2.0.
    ent_reg = er.async_get(hass)
    if old := ent_reg.async_get_entity_id("image", DOMAIN, f"{entry.entry_id}_artist_slideshow"):
        ent_reg.async_remove(old)
    async_add_entities(MusicInfoImage(coordinator, k, fn) for k, fn in IMAGES.items())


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
            self._prefetch_url = url
            self._prefetch = self.hass.async_create_background_task(
                self._async_prefetch(url), f"{self.entity_id} prefetch"
            )
        return True

    async def _async_prefetch(self, url: str) -> None:
        if url != self._url or self._cached_image is not None:
            return
        image = await self._async_load_image_from_url(url)
        if image is not None and url == self._url:
            self._cached_image = image
            self._attr_content_type = image.content_type

    async def async_image(self) -> bytes | None:
        """Serve the picture, waiting for a download already under way instead of starting another."""
        task = getattr(self, "_prefetch", None)
        if task is not None and not task.done() and getattr(self, "_prefetch_url", None) == self._url:
            try:
                await asyncio.shield(task)
            except Exception:  # noqa: BLE001 - fall back to a normal download below
                pass
        return await super().async_image()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._set_url(self._current_url())
        super()._handle_coordinator_update()

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not self._url:
            return None
        return {"url": self._url, "artist": self.info.get("artist")}
