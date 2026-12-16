"""Sensors for the FAW-Volkswagen integration."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN, MANUFACTURER, SENSORS
from .coordinator import FawvwCoordinator
from .entity import device_info_for

_LOGGER = logging.getLogger(__name__)


def _device_info(coordinator: FawvwCoordinator) -> dict[str, Any]:
    return device_info_for(coordinator)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: FawvwCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[SensorEntity] = [
        FawvwSensor(coordinator, key, spec) for key, spec in SENSORS.items()
    ]
    entities.append(FawvwUpdatedSensor(coordinator))
    entities.append(FawvwLocationSensor(coordinator))
    entities.append(FawvwRawStatusSensor(coordinator))
    async_add_entities(entities)


class FawvwSensor(CoordinatorEntity[FawvwCoordinator], SensorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator: FawvwCoordinator, key: str, spec: dict[str, Any]) -> None:
        super().__init__(coordinator)
        self._key = key
        self._attr_name = spec["name"]
        self._attr_unique_id = f"{coordinator.vin}_{key}"
        self._attr_native_unit_of_measurement = spec.get("unit")
        self._attr_icon = spec.get("icon")
        dc = spec.get("device_class")
        if dc:
            try:
                self._attr_device_class = SensorDeviceClass(dc)
            except ValueError:
                pass
        sc = spec.get("state_class")
        if sc:
            try:
                self._attr_state_class = SensorStateClass(sc)
            except ValueError:
                pass

    @property
    def native_value(self) -> Any:
        status = (self.coordinator.data or {}).get("status") or {}
        value = status.get(self._key)
        if value is None:
            return None
        if isinstance(value, float) and value.is_integer():
            return int(value)
        return value

    @property
    def device_info(self) -> dict[str, Any]:
        return _device_info(self.coordinator)


class FawvwUpdatedSensor(CoordinatorEntity[FawvwCoordinator], SensorEntity):
    """数据更新时间：云端 TSS 收到主车况快照的时间（不是 HA 轮询时间）。"""

    _attr_has_entity_name = True
    _attr_name = "数据更新"
    _attr_icon = "mdi:clock-check-outline"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: FawvwCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.vin}_updated"

    @property
    def device_info(self) -> dict[str, Any]:
        return _device_info(self.coordinator)

    @property
    def native_value(self) -> datetime | None:
        status = (self.coordinator.data or {}).get("status") or {}
        value = status.get("last_update")
        if not value:
            return None
        return dt_util.parse_datetime(str(value))


class FawvwLocationSensor(CoordinatorEntity[FawvwCoordinator], SensorEntity):
    """位置·地址：逆地理编码后的地址；没解析出来就退回 "lat, lon"。"""

    _attr_has_entity_name = True
    _attr_name = "位置·地址"
    _attr_icon = "mdi:map-marker"

    def __init__(self, coordinator: FawvwCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.vin}_address"

    @property
    def device_info(self) -> dict[str, Any]:
        return _device_info(self.coordinator)

    @property
    def native_value(self) -> str | None:
        if self.coordinator.address:
            return self.coordinator.address[:250]
        pos = (self.coordinator.data or {}).get("position") or {}
        lat, lon = pos.get("latitude"), pos.get("longitude")
        if lat is None or lon is None:
            return None
        return f"{lat}, {lon}"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        pos = (self.coordinator.data or {}).get("position") or {}
        return {
            "latitude": pos.get("latitude"),
            "longitude": pos.get("longitude"),
            "position_ts": pos.get("ts"),
            "position_stale": bool(
                (self.coordinator.data or {}).get("position_stale")
            ),
        }


class FawvwRawStatusSensor(CoordinatorEntity[FawvwCoordinator], SensorEntity):
    """原始状态（诊断）：把 textId -> value 全量放进属性。

    默认禁用（参考领克原始状态）：它是几十个字段的大 JSON 属性，
    日常没必要占设备页/recorder，排障时在实体注册表里手动启用即可。
    """

    _attr_has_entity_name = True
    _attr_name = "原始状态"
    _attr_icon = "mdi:code-json"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: FawvwCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.vin}_raw_status"

    @property
    def device_info(self) -> dict[str, Any]:
        return _device_info(self.coordinator)

    @property
    def native_value(self) -> str | None:
        status = (self.coordinator.data or {}).get("status") or {}
        return status.get("last_update")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        status = (self.coordinator.data or {}).get("status") or {}
        raw = status.get("raw") or {}
        attrs: dict[str, Any] = {}
        for fid, item in raw.items():
            key = item.get("textId") or fid
            # 同一 textId 出现多次（如多个车门的 door_closed）时用 id 后缀区分
            if key in attrs:
                key = f"{key}_{fid[-4:]}"
            attrs[key] = item.get("value")
        return attrs
