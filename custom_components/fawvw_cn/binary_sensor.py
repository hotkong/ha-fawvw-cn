"""Binary sensors for body closures reported by the FAW-VW cloud."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CLOSURE_DETAIL_SENSORS, CLOSURE_SENSORS, DOMAIN
from .coordinator import FawvwCoordinator
from .entity import device_info_for


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: FawvwCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[BinarySensorEntity] = [
        FawvwClosureBinarySensor(coordinator, key, spec)
        for key, spec in CLOSURE_SENSORS.items()
    ]
    entities.extend(
        FawvwClosureDetailBinarySensor(coordinator, group, key, spec)
        for group, specs in CLOSURE_DETAIL_SENSORS.items()
        for key, spec in specs.items()
    )
    async_add_entities(entities)


class FawvwClosureBinarySensor(
    CoordinatorEntity[FawvwCoordinator], BinarySensorEntity
):
    """车门/前舱/后备箱/车灯/车窗/天窗。

    is_on=True 表示“未正常关闭”（门/窗/盖打开，或驻车灯未关）。
    车灯字段的 enum：0=不支持，1=无效，2=关闭，3=左，4=右，5=两侧。
    """

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: FawvwCoordinator, key: str, spec: dict[str, Any]
    ) -> None:
        super().__init__(coordinator)
        self._key = key
        self._attr_name = spec["name"]
        self._base_icon = spec.get("icon")
        self._attr_unique_id = f"{coordinator.vin}_closure_{key}"
        device_class = spec.get("device_class")
        if device_class:
            self._attr_device_class = BinarySensorDeviceClass(device_class)

    @property
    def device_info(self) -> dict[str, Any]:
        return device_info_for(self.coordinator)

    def _closure(self) -> dict[str, Any]:
        status = (self.coordinator.data or {}).get("status") or {}
        return status.get("closure") or {}

    @property
    def is_on(self) -> bool | None:
        closure = self._closure()
        if self._key == "doors":
            return closure.get("doors_open")
        if self._key == "windows":
            return closure.get("windows_open")
        if self._key == "lights":
            return (closure.get("lights") or {}).get("on")
        return (closure.get(self._key) or {}).get("open")

    @property
    def icon(self) -> str | None:
        closure = self._closure()
        if self._key == "doors":
            opened = closure.get("doors_open")
            if opened is True:
                return "mdi:car-door-lock-open"
            if opened is False:
                return "mdi:car-door-lock"
            return "mdi:car-door"
        if self._key == "windows":
            opened = closure.get("windows_open")
            if opened is True:
                return "mdi:car-windshield-outline"
            if opened is False:
                return "mdi:car-windshield"
            return self._base_icon
        if self._key == "lights":
            on = (closure.get("lights") or {}).get("on")
            if on is True:
                return "mdi:car-light-alert"
            if on is False:
                return "mdi:car-light-high"
            return "mdi:car-light-dimmed"
        if self._key == "sunroof":
            opened = (closure.get("sunroof") or {}).get("open")
            if opened is True:
                return "mdi:window-open-variant"
            if opened is False:
                return "mdi:window-closed-variant"
            return "mdi:window-closed-variant"
        return self._base_icon

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        closure = self._closure()
        if self._key == "doors":
            return {"doors": list((closure.get("doors") or {}).values())}
        if self._key == "windows":
            return {"windows": list((closure.get("windows") or {}).values())}
        if self._key == "lights":
            return closure.get("lights") or {}
        return closure.get(self._key) or {}


class FawvwClosureDetailBinarySensor(
    CoordinatorEntity[FawvwCoordinator], BinarySensorEntity
):
    """单扇车门/侧车窗的开启状态；锁状态、开度等保留在该实体属性里。"""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: FawvwCoordinator,
        group: str,
        key: str,
        spec: dict[str, Any],
    ) -> None:
        super().__init__(coordinator)
        self._group = group
        self._key = key
        self._attr_name = spec["name"]
        self._attr_unique_id = f"{coordinator.vin}_closure_{group}_{key}"
        self._attr_device_class = BinarySensorDeviceClass(spec["device_class"])
        self._attr_icon = spec.get("icon")

    @property
    def device_info(self) -> dict[str, Any]:
        return device_info_for(self.coordinator)

    @property
    def _item(self) -> dict[str, Any]:
        status = (self.coordinator.data or {}).get("status") or {}
        closure = status.get("closure") or {}
        return (closure.get(self._group) or {}).get(self._key) or {}

    @property
    def is_on(self) -> bool | None:
        return self._item.get("open")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return dict(self._item)
