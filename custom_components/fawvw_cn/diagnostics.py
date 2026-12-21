"""Diagnostics support: a redacted snapshot of entry + coordinator state.

Exposed as 设置 → 设备与服务 → 一汽大众 → 下载诊断信息.
Tokens / VIN / mobile are never included — only set/missing flags.
"""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .coordinator import FawvwCoordinator

_SENSITIVE_KEYS = (
    "refresh_token",
    "vin",
    "mobile",
    "client_id",
    "sign_secret",
    "vrf_key",
    "did",
    "oneapp_access_token",
    "oneapp_refresh_token",
)


def _flags(data: dict[str, Any]) -> dict[str, str]:
    return {k: "set" if data.get(k) else "missing" for k in _SENSITIVE_KEYS}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    coordinator: FawvwCoordinator | None = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    data = (coordinator.data if coordinator else None) or {}
    status = data.get("status") or {}
    position = data.get("position") or {}
    return {
        "entry": {
            "title": entry.title,
            "version": entry.version,
            "options": dict(entry.options),
            "credentials": _flags(dict(entry.data)),
        },
        "coordinator": {
            "last_update_success": coordinator.last_update_success if coordinator else None,
            "last_ok_ts": coordinator.last_ok_ts if coordinator else None,
            "update_interval_seconds": (
                coordinator.update_interval.total_seconds()
                if coordinator and coordinator.update_interval
                else None
            ),
            "access_token_set": bool(coordinator and coordinator.access_token),
            "access_exp": coordinator.access_exp if coordinator else None,
            "refresh_token_set": bool(coordinator and coordinator.refresh_token),
            "oneapp_access_token_set": bool(
                coordinator and coordinator.oneapp_access_token
            ),
            "oneapp_refresh_token_set": bool(
                coordinator and coordinator.oneapp_refresh_token
            ),
            "status_field_count": len(status.get("raw") or {}),
            "has_position": bool(position),
            "position_ts": position.get("ts"),
            "position_stale": bool(data.get("position_stale")),
            "position_source": data.get("position_source"),
        },
    }
