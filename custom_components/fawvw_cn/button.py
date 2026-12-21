"""Button：本地刷新车况 / 请求车辆重新上报。"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any

import aiohttp
from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import FawvwApiError
from .const import DOMAIN
from .coordinator import FawvwCoordinator
from .entity import FawvwEntity

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: FawvwCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            FawvwRefreshButton(coordinator),
            FawvwRequestStatusButton(coordinator),
        ]
    )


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


class FawvwRequestStatusButton(FawvwEntity, ButtonEntity):
    """按一下 = 请求车端重新上报一次状态，并等待 VSR 任务完成。"""

    _attr_name = "请求车辆上报"
    _attr_icon = "mdi:cloud-upload"
    _attr_should_poll = False
    _MIN_INTERVAL = 60.0

    def __init__(self, coordinator: FawvwCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.vin}_request_status"
        self._pending: asyncio.Task | None = None
        self._last_started: float | None = None
        self._last_request_id: str | None = None
        self._last_status: str | None = None
        self._last_error: str | None = None
        self._last_request_at: str | None = None

    @property
    def available(self) -> bool:
        # 请求接口可能失败；按钮保留，方便手动重试
        return True

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "last_request_id": self._last_request_id,
            "last_status": self._last_status,
            "last_error": self._last_error,
            "last_request_at": self._last_request_at,
            "in_progress": self._pending is not None and not self._pending.done(),
        }

    async def async_press(self) -> None:
        if self._pending is not None and not self._pending.done():
            _LOGGER.debug("fawvw: request_status already in progress")
            return
        now = time.monotonic()
        if (
            self._last_started is not None
            and now - self._last_started < self._MIN_INTERVAL
        ):
            _LOGGER.debug(
                "fawvw: request_status cooldown, %.0fs remaining",
                self._MIN_INTERVAL - (now - self._last_started),
            )
            return
        self._last_started = now
        self._last_request_id = None
        self._last_status = None
        self._last_error = None
        self._last_request_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self._pending = self.hass.async_create_task(
            self._async_request_status(),
            name=f"{self.coordinator.name} request vehicle status",
        )
        # 让界面立刻看到 in_progress / last_request_at；任务完成后再写一次最终结果。
        self.async_write_ha_state()

    async def _async_request_status(self) -> None:
        try:
            result = await self.coordinator.async_request_status_report()
            self._last_request_id = result.get("request_id")
            self._last_status = result.get("state")
            if self._last_status is None and self._last_request_id:
                self._last_status = "requested"
            if result.get("ok") is False:
                self._last_error = str(result.get("error") or "request failed")
            elif result.get("job_error"):
                self._last_error = str(result.get("job_error"))
            elif str(self._last_status or "").lower() in (
                "request_failed",
                "failed",
            ):
                self._last_error = str(self._last_status)
        except (FawvwApiError, aiohttp.ClientError, TimeoutError) as err:
            self._last_error = str(err)
            _LOGGER.error("fawvw: request status failed: %s", err)
        except Exception as err:  # noqa: BLE001
            self._last_error = str(err) or err.__class__.__name__
            _LOGGER.exception("fawvw: unexpected error requesting status")
        finally:
            self._pending = None
            if self.hass is not None:
                self.async_write_ha_state()
