"""Base entity for MusicInfoPlus."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, VERSION
from .coordinator import MusicInfoCoordinator


class MusicInfoEntity(CoordinatorEntity[MusicInfoCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: MusicInfoCoordinator, key: str) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="MusicInfoPlus",
            model=coordinator.player,
            sw_version=VERSION,
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def info(self) -> dict[str, Any]:
        return self.coordinator.data or {}
