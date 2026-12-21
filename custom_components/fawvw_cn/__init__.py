"""Setup for the FAW-Volkswagen (一汽大众) integration."""

from __future__ import annotations

import logging
from typing import Any

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.helpers.storage import Store

from .api import FawvwApiError
from .const import (
    CONF_AMAP_KEY,
    CONF_CLIENT_ID,
    CONF_DID,
    CONF_GEOCODE_PROVIDER,
    CONF_ONAPP_ACCESS_TOKEN,
    CONF_ONAPP_REFRESH_TOKEN,
    CONF_SCAN_INTERVAL,
    CONF_SIGN_SECRET,
    DEFAULT_CLIENT_ID,
    DEFAULT_FAL_BASE,
    DEFAULT_GEOCODE_PROVIDER,
    DEFAULT_MAL_BASE,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .coordinator import (
    FawvwCoordinator,
    LOCATION_STORAGE_VERSION,
    location_store_key,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.DEVICE_TRACKER,
]


def _entry_client_id(data: dict) -> str:
    """Return the entry Client ID or the built-in App 4.29.0 value."""
    return str(data.get(CONF_CLIENT_ID) or DEFAULT_CLIENT_ID).strip()


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    data = entry.data
    options = entry.options
    client_id = _entry_client_id(data)
    if not data.get(CONF_CLIENT_ID):
        # v0.3.0 起 Client ID 是内置值；旧条目缺失时自动补写，避免误触发 reauth。
        data = {**data, CONF_CLIENT_ID: client_id}
        hass.config_entries.async_update_entry(entry, data=data)
    coordinator = FawvwCoordinator(
        hass,
        config_entry=entry,
        refresh_token=data["refresh_token"],
        client_id=client_id,
        vin=data["vin"],
        mal_base=data.get("mal_base") or DEFAULT_MAL_BASE,
        fal_base=data.get("fal_base") or DEFAULT_FAL_BASE,
        scan_interval=int(options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)),
        geocode_provider=str(
            options.get(CONF_GEOCODE_PROVIDER, DEFAULT_GEOCODE_PROVIDER)
        ),
        amap_key=str(options.get(CONF_AMAP_KEY, "") or ""),
        device_name=data.get("device_name") or "一汽大众",
        model_name=data.get("model_name") or "",
        oneapp_access_token=str(data.get(CONF_ONAPP_ACCESS_TOKEN) or ""),
        oneapp_refresh_token=str(data.get(CONF_ONAPP_REFRESH_TOKEN) or ""),
        oneapp_did=str(data.get(CONF_DID) or ""),
        sign_secret=str(data.get(CONF_SIGN_SECRET) or ""),
    )
    if not data.get(CONF_ONAPP_ACCESS_TOKEN):
        _LOGGER.warning(
            "fawvw: oneapp accessToken 未保存，实时位置暂时回退到停车位置；"
            "在集成里重新认证一次后自动启用实时定位"
        )
    await coordinator.async_restore_last_location()
    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_options))
    if not hass.services.has_service(DOMAIN, "request_status"):

        async def _async_request_status(call: ServiceCall) -> dict[str, Any]:
            coordinators = list(hass.data.get(DOMAIN, {}).values())
            if len(coordinators) != 1:
                return {
                    "ok": False,
                    "error": f"expected exactly one fawvw entry, got {len(coordinators)}",
                }
            try:
                return await coordinators[0].async_request_status_report()
            except (FawvwApiError, aiohttp.ClientError, TimeoutError) as err:
                _LOGGER.error("fawvw: request status failed: %s", err)
                return {"ok": False, "error": str(err)}

        hass.services.async_register(
            DOMAIN,
            "request_status",
            _async_request_status,
            supports_response=SupportsResponse.OPTIONAL,
        )
    return True


async def _async_update_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """仅当选项变化时 reload 条目。

    coordinator 在 refresh_token 轮换时会 async_update_entry(data=...)，这同样会
    触发 update listener；若无条件 reload，所有实体会短暂 unavailable。
    """
    coordinator: FawvwCoordinator | None = hass.data.get(DOMAIN, {}).get(
        entry.entry_id
    )
    if coordinator is not None and coordinator.entry_options == dict(entry.options):
        return
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """删除条目时清理按条目保存的最后已知位置。"""
    await Store(
        hass, LOCATION_STORAGE_VERSION, location_store_key(entry.entry_id)
    ).async_remove()
