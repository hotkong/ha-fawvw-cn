"""GPS tracker from /api/bs/cf/v1/vehicles/{vin}/position."""

from __future__ import annotations

from typing import Any

from homeassistant.components.device_tracker import SourceType, TrackerEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import FawvwCoordinator


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: FawvwCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([FawvwTracker(coordinator)])


class FawvwTracker(CoordinatorEntity[FawvwCoordinator], TrackerEntity):
    # 主实体：name=None，HA 设备页会把它显示在分界线上方（同领克集成做法）
    _attr_name = None
    _attr_icon = "mdi:car"
    _attr_has_entity_name = True
    # TrackerEntity 默认可能带 DIAGNOSTIC，显式保持为普通主实体
    _attr_entity_category = None

    def __init__(self, coordinator: FawvwCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.vin}_tracker"

    @property
    def device_info(self) -> dict[str, Any]:
        return {
            "identifiers": {(DOMAIN, self.coordinator.vin)},
            "name": self.coordinator.device_name,
            "manufacturer": MANUFACTURER,
            "model": self.coordinator.model_name or None,
        }

    @property
    def _pos(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get("position") or {}

    @property
    def latitude(self) -> float | None:
        try:
            return float(self._pos.get("latitude"))
        except (TypeError, ValueError):
            return None

    @property
    def longitude(self) -> float | None:
        try:
            return float(self._pos.get("longitude"))
        except (TypeError, ValueError):
            return None

    @property
    def source_type(self) -> SourceType:
        return SourceType.GPS

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        pos = self._pos
        attrs: dict[str, Any] = {"position_ts": pos.get("ts")}
        attrs["position_stale"] = bool(
            (self.coordinator.data or {}).get("position_stale")
        )
        attrs["position_source"] = (self.coordinator.data or {}).get(
            "position_source"
        ) or pos.get("source")
        if pos.get("driving_status") is not None:
            attrs["driving_status"] = pos.get("driving_status")
        if pos.get("speed") is not None:
            attrs["gps_speed"] = pos.get("speed")
        if pos.get("gcj02_latitude") is not None:
            attrs["gcj02"] = f"{pos.get('gcj02_latitude')}, {pos.get('gcj02_longitude')}"
        if self.coordinator.address:
            attrs["address"] = self.coordinator.address
        return attrs
