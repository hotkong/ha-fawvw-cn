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

from .const import DOMAIN, HEALTH_SYSTEMS, MANUFACTURER, SENSORS
from .coordinator import FawvwCoordinator
from .entity import device_info_for

_LOGGER = logging.getLogger(__name__)

# 健康系统异常时的图标（正常时用 const.HEALTH_SYSTEMS 里的车系图标）
_HEALTH_ALERT_ICONS = {
    "engine": "mdi:alert-circle",
    "brake": "mdi:car-brake-alert",
    "tire": "mdi:car-tire-alert",
    "lighting": "mdi:car-light-alert",
    "assistance": "mdi:alert-circle",
    "comfort": "mdi:alert-circle",
}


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
    entities.extend(
        FawvwHealthSystemSensor(coordinator, key, spec)
        for key, spec in HEALTH_SYSTEMS.items()
    )
    entities.append(FawvwHealthScoreSensor(coordinator))
    entities.append(FawvwHealthSummarySensor(coordinator))
    entities.append(FawvwHealthWarningsSensor(coordinator))
    entities.append(FawvwHealthUpdatedSensor(coordinator))
    entities.append(FawvwClosureSummarySensor(coordinator))
    entities.append(FawvwDrivingStatusSensor(coordinator))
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
    """车况·云端接收时间：云端 TSS 收到主车况快照的时间（不是 HA 轮询时间）。"""

    _attr_has_entity_name = True
    _attr_name = "车况·云端接收时间"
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
            "position_source": (self.coordinator.data or {}).get(
                "position_source"
            ) or pos.get("source"),
        }


class FawvwRawStatusSensor(CoordinatorEntity[FawvwCoordinator], SensorEntity):
    """原始状态（诊断）：保留 /status 的原始 JSON 响应。

    `raw_response` 是 `/status` 的原始 JSON（StoredVehicleDataResponse）。
    默认禁用（参考领克原始状态）：属性体积较大，排障时再手动启用。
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
        return {
            "raw_field_count": len(raw),
            "raw_response": status.get("raw_response"),
        }


class FawvwHealthSystemSensor(CoordinatorEntity[FawvwCoordinator], SensorEntity):
    """健康报告里的 6 个系统检测项：正常 / 异常。"""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: FawvwCoordinator, key: str, spec: dict[str, Any]
    ) -> None:
        super().__init__(coordinator)
        self._health_key = key
        self._attr_name = spec["name"]
        self._normal_icon = spec.get("icon")
        self._attr_unique_id = f"{coordinator.vin}_health_{key}"

    @property
    def device_info(self) -> dict[str, Any]:
        return _device_info(self.coordinator)

    @property
    def native_value(self) -> str | None:
        health = (self.coordinator.data or {}).get("health") or {}
        return (health.get("systems") or {}).get(self._health_key)

    @property
    def icon(self) -> str | None:
        health = (self.coordinator.data or {}).get("health") or {}
        value = (health.get("systems") or {}).get(self._health_key)
        if value == "异常":
            return _HEALTH_ALERT_ICONS.get(self._health_key, "mdi:alert-circle")
        if value == "正常":
            return self._normal_icon
        return "mdi:help-circle-outline"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "warning_count": (
                ((self.coordinator.data or {}).get("health") or {}).get("warning_count")
            )
        }


class FawvwHealthScoreSensor(CoordinatorEntity[FawvwCoordinator], SensorEntity):
    _attr_has_entity_name = True
    _attr_name = "健康·评分"
    _attr_native_unit_of_measurement = "分"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: FawvwCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.vin}_health_score"

    @property
    def device_info(self) -> dict[str, Any]:
        return _device_info(self.coordinator)

    @property
    def native_value(self) -> Any:
        health = (self.coordinator.data or {}).get("health") or {}
        return health.get("score")

    @property
    def icon(self) -> str | None:
        health = (self.coordinator.data or {}).get("health") or {}
        score = health.get("score")
        warning_count = health.get("warning_count")
        if warning_count is None:
            return "mdi:shield-outline"
        if warning_count > 0:
            return "mdi:shield-alert"
        if score is None:
            return "mdi:shield-outline"
        return "mdi:shield-check"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        health = (self.coordinator.data or {}).get("health") or {}
        return {
            "warning_count": health.get("warning_count"),
        }


class FawvwHealthSummarySensor(CoordinatorEntity[FawvwCoordinator], SensorEntity):
    _attr_has_entity_name = True
    _attr_name = "健康·状态"

    def __init__(self, coordinator: FawvwCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.vin}_health_summary"

    @property
    def device_info(self) -> dict[str, Any]:
        return _device_info(self.coordinator)

    @property
    def native_value(self) -> str | None:
        health = (self.coordinator.data or {}).get("health") or {}
        return health.get("summary")

    @property
    def icon(self) -> str | None:
        health = (self.coordinator.data or {}).get("health") or {}
        warning_count = health.get("warning_count")
        if warning_count is None:
            return "mdi:help-circle-outline"
        return "mdi:alert-circle-outline" if warning_count else "mdi:check-circle-outline"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        health = (self.coordinator.data or {}).get("health") or {}
        return {
            "warnings": health.get("warnings") or [],
            "warning_count": health.get("warning_count"),
            "raw_warning_count": health.get("raw_warning_count"),
            "report_time": health.get("report_time"),
        }


class FawvwHealthWarningsSensor(CoordinatorEntity[FawvwCoordinator], SensorEntity):
    _attr_has_entity_name = True
    _attr_name = "健康·告警数"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: FawvwCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.vin}_health_warnings"

    @property
    def device_info(self) -> dict[str, Any]:
        return _device_info(self.coordinator)

    @property
    def native_value(self) -> Any:
        health = (self.coordinator.data or {}).get("health") or {}
        return health.get("warning_count")

    @property
    def icon(self) -> str | None:
        health = (self.coordinator.data or {}).get("health") or {}
        warning_count = health.get("warning_count")
        if warning_count is None:
            return "mdi:help-circle-outline"
        return "mdi:alert-circle" if warning_count else "mdi:check-circle-outline"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        health = (self.coordinator.data or {}).get("health") or {}
        return {
            "warnings": health.get("warnings") or [],
            "raw_warning_count": health.get("raw_warning_count"),
        }


class FawvwHealthUpdatedSensor(CoordinatorEntity[FawvwCoordinator], SensorEntity):
    _attr_has_entity_name = True
    _attr_name = "健康·车辆上报时间"
    _attr_icon = "mdi:clock-check-outline"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: FawvwCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.vin}_health_updated"

    @property
    def device_info(self) -> dict[str, Any]:
        return _device_info(self.coordinator)

    @property
    def native_value(self) -> datetime | None:
        health = (self.coordinator.data or {}).get("health") or {}
        value = health.get("report_time")
        if not value:
            return None
        return dt_util.parse_datetime(str(value))


class FawvwClosureSummarySensor(CoordinatorEntity[FawvwCoordinator], SensorEntity):
    """App 弹层标题：正常关闭 / 未关闭 / 未知。"""

    _attr_has_entity_name = True
    _attr_name = "车身·状态"

    def __init__(self, coordinator: FawvwCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.vin}_closure_summary"

    @property
    def device_info(self) -> dict[str, Any]:
        return _device_info(self.coordinator)

    @property
    def native_value(self) -> str | None:
        status = (self.coordinator.data or {}).get("status") or {}
        return (status.get("closure") or {}).get("summary")

    @property
    def icon(self) -> str | None:
        status = (self.coordinator.data or {}).get("status") or {}
        summary = (status.get("closure") or {}).get("summary")
        if summary == "正常关闭":
            return "mdi:check-circle-outline"
        if summary == "未关闭":
            return "mdi:alert-circle-outline"
        return "mdi:help-circle-outline"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        status = (self.coordinator.data or {}).get("status") or {}
        closure = status.get("closure") or {}
        return {
            "all_closed": closure.get("all_closed"),
            "status_update": status.get("last_update"),
        }


class FawvwDrivingStatusSensor(CoordinatorEntity[FawvwCoordinator], SensorEntity):
    """App 的车辆行驶状态（oneapp get-gps-list 的 drivingStatus）。"""

    _attr_has_entity_name = True
    _attr_name = "行驶状态"
    _attr_icon = "mdi:car"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["RUNNING", "STOPPED"]

    def __init__(self, coordinator: FawvwCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.vin}_driving_status"

    @property
    def device_info(self) -> dict[str, Any]:
        return _device_info(self.coordinator)

    @property
    def _position(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get("position") or {}

    @property
    def native_value(self) -> str | None:
        data = self.coordinator.data or {}
        if data.get("position_stale") or data.get("position_source") != "oneapp_gps":
            return None
        status = str(self._position.get("driving_status") or "").upper()
        if status in self._attr_options:
            return status
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data or {}
        position = self._position
        return {
            "driving_status": position.get("driving_status"),
            "collect_time": position.get("collect_time"),
            "position_ts": position.get("ts"),
            "position_source": data.get("position_source"),
        }
