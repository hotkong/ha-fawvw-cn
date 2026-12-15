"""Button：按一下立刻刷新一次车况（不等轮询周期）。"""

from __future__ import annotations

import asyncio

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import FawvwCoordinator
from .entity import FawvwEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: FawvwCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([FawvwRefreshButton(coordinator)])


class FawvwRefreshButton(FawvwEntity, ButtonEntity):
    """按一下 = 立刻拉一次 status/position。"""

    _attr_name = "刷新车况"
    _attr_icon = "mdi:refresh"
    _attr_should_poll = False

    def __init__(self, coordinator: FawvwCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.vin}_refresh"
        self._pending: asyncio.Task | None = None

    @property
    def available(self) -> bool:
        # 接口失败时也让按钮可用——它正是用来手动重试的
        return True

    async def async_press(self) -> None:
        if self._pending is not None and not self._pending.done():
            return
        self._pending = self.hass.async_create_task(
            self.coordinator.async_refresh(),
            name=f"{self.coordinator.name} manual refresh",
        )
