"""Coordinator: in-place MBB token refresh + poll status/position."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    FawvwApiError,
    extract_request_id,
    get_health_report,
    get_operation_user_id,
    get_position,
    get_status,
    get_status_request_job,
    jwt_exp,
    now_expiry,
    parse_health_report,
    parse_oneapp_position,
    parse_position,
    parse_status,
    refresh_access,
    request_status_update,
)
from .const import (
    CONF_ONAPP_ACCESS_TOKEN,
    CONF_ONAPP_REFRESH_TOKEN,
    DEFAULT_FAL_BASE,
    DEFAULT_GEOCODE_PROVIDER,
    DEFAULT_MAL_BASE,
    DOMAIN,
)
from .geocode import async_reverse_geocode
from .oneapp import (
    OneAppError,
    get_vehicle_gps_list,
    refresh_oneapp_access_token,
)

_LOGGER = logging.getLogger(__name__)
LOCATION_STORAGE_VERSION = 1


def location_store_key(entry_key: str) -> str:
    """Return the Store key for the last-known location."""
    return f"{DOMAIN}_{entry_key}_last_location"


def _position_timestamp(position: dict[str, Any] | None) -> datetime | None:
    """Parse a position's ts (ISO string or epoch) as UTC."""
    if not position:
        return None
    value = position.get("ts")
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        stamp = float(value)
        if stamp > 10_000_000_000:
            stamp /= 1000.0
        try:
            return datetime.fromtimestamp(stamp, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _position_is_older(
    candidate: dict[str, Any] | None, previous: dict[str, Any] | None
) -> bool:
    """Return True when candidate is definitively older than previous."""
    candidate_ts = _position_timestamp(candidate)
    previous_ts = _position_timestamp(previous)
    return (
        candidate_ts is not None
        and previous_ts is not None
        and candidate_ts < previous_ts
    )


class FawvwCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """轮询车况；access_token 过期前自动用 refresh_token 续期。"""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        config_entry: ConfigEntry | None = None,
        refresh_token: str,
        client_id: str,
        vin: str,
        mal_base: str = DEFAULT_MAL_BASE,
        fal_base: str = DEFAULT_FAL_BASE,
        scan_interval: int = 300,
        geocode_provider: str = DEFAULT_GEOCODE_PROVIDER,
        amap_key: str = "",
        device_name: str = "一汽大众",
        model_name: str = "",
        oneapp_access_token: str = "",
        oneapp_refresh_token: str = "",
        oneapp_did: str = "",
        sign_secret: str = "",
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=scan_interval),
        )
        self._session = async_get_clientsession(hass)
        self.config_entry = config_entry
        # 用于区分“refresh_token 写回”与“用户修改选项”触发的 entry 更新；
        # 前者不应让集成整体 reload（见 __init__._async_update_options）。
        self.entry_options = (
            dict(config_entry.options) if config_entry is not None else {}
        )
        self.refresh_token = refresh_token
        self.client_id = client_id
        self.vin = vin
        self.mal_base = mal_base or DEFAULT_MAL_BASE
        self.fal_base = fal_base or DEFAULT_FAL_BASE
        self.device_name = device_name
        self.model_name = model_name
        self._geocode_provider = geocode_provider
        self._amap_key = amap_key
        self.address: str | None = None
        self._address_key: tuple[float, float] | None = None
        self._address_ts: float = 0.0
        self.access_token = ""
        self.access_exp = 0.0
        self.last_ok_ts = 0.0
        entry_key = config_entry.entry_id if config_entry is not None else vin
        self._store = Store(
            hass, LOCATION_STORAGE_VERSION, location_store_key(entry_key)
        )
        self._stored_position: dict[str, Any] | None = None
        self._stored_address: str | None = None
        self.user_id: str | None = None
        self.oneapp_access_token = oneapp_access_token
        self.oneapp_refresh_token = oneapp_refresh_token
        self.oneapp_did = oneapp_did
        self.sign_secret = sign_secret

    async def async_restore_last_location(self) -> None:
        """恢复上次有效位置（重启后仍能显示最后已知位置）。"""
        try:
            stored = await self._store.async_load() or {}
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("fawvw: load last location failed: %s", err)
            return
        position = stored.get("position")
        if not isinstance(position, dict):
            return
        if position.get("latitude") is None or position.get("longitude") is None:
            return
        self._stored_position = position
        address = stored.get("address")
        if isinstance(address, str) and address:
            self._stored_address = address
            self.address = address

    # ------------------------------------------------------------------ token
    async def _async_refresh_token(self) -> None:
        try:
            data = await refresh_access(
                self._session, self.refresh_token, self.client_id
            )
        except FawvwApiError as err:
            # refresh_token 过期/失效 → 让 HA 自动进入重新认证（reauth）流程
            if err.status in (400, 401, 403):
                raise ConfigEntryAuthFailed(
                    f"refresh_token 失效，需要重新认证: {err}"
                ) from err
            raise
        self.access_token = data["access_token"]
        self.access_exp = jwt_exp(self.access_token) or now_expiry(data)
        new_refresh = data.get("refresh_token")
        if new_refresh and new_refresh != self.refresh_token:
            # 少数情况下服务器会轮换 refresh_token：写回 entry，保证重启后仍用最新的
            self.refresh_token = new_refresh
            if self.config_entry is not None:
                self.hass.config_entries.async_update_entry(
                    self.config_entry,
                    data={**dict(self.config_entry.data), "refresh_token": new_refresh},
                )
                _LOGGER.debug("fawvw: rotated refresh_token persisted to entry")
        _LOGGER.debug("fawvw: access token refreshed, exp=%s", self.access_exp)

    async def _async_ensure_token(self, force: bool = False) -> None:
        if not force and self.access_token and self.access_exp > time.time() + 120:
            return
        await self._async_refresh_token()

    async def async_request_status_report(self) -> dict[str, Any]:
        """手动请求车端重新上报一次状态，并等待 VSR 请求完成。"""
        await self._async_ensure_token()
        response = await request_status_update(
            self._session, self.access_token, self.vin, self.fal_base
        )
        request_id = extract_request_id(response)
        result: dict[str, Any] = {
            "ok": True,
            "request_id": request_id,
            "response": response,
        }
        if not request_id:
            return result
        for _ in range(6):
            await asyncio.sleep(5)
            try:
                job = await get_status_request_job(
                    self._session,
                    self.access_token,
                    self.vin,
                    request_id,
                    self.fal_base,
                )
            except (FawvwApiError, aiohttp.ClientError, TimeoutError) as err:
                result["job_error"] = str(err)
                break
            result["job"] = job
            request_status = (job.get("requestStatusResponse") or {}).get("status")
            if request_status:
                result["state"] = str(request_status)
            if str(request_status or "").lower() in (
                "request_successful",
                "request_failed",
                "succeeded",
                "failed",
            ):
                break
        if str(result.get("state") or "").lower() in (
            "request_successful",
            "succeeded",
        ):
            await self.async_request_refresh()
        return result

    async def async_address(self, latitude: float, longitude: float) -> str | None:
        """逆地理编码（带缓存；失败不影响定位）。"""
        return await async_reverse_geocode(
            self.hass, self._geocode_provider, self._amap_key, latitude, longitude
        )

    async def _async_resolve_address(self, position: dict[str, Any] | None) -> None:
        """坐标变化时做一次逆地理编码，结果缓存到 self.address 供传感器读取。"""
        if not position:
            return
        try:
            lat = float(position.get("latitude"))
            lon = float(position.get("longitude"))
        except (TypeError, ValueError):
            return
        key = (round(lat, 3), round(lon, 3))
        now = time.time()
        if key == self._address_key:
            # 同一坐标已有地址就不再问；上次失败时按 1 小时节流重试
            if self.address or now - self._address_ts < 3600:
                return
        self._address_key = key
        self._address_ts = now
        try:
            address = await self.async_address(lat, lon)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            _LOGGER.debug("fawvw: reverse geocode failed: %s", err)
            return
        if address:
            self.address = address

    async def _async_refresh_oneapp_access(self) -> bool:
        """续 oneapp accessToken；没有 refreshToken 时返回 False。"""
        if not (
            self.oneapp_refresh_token and self.oneapp_did and self.sign_secret
        ):
            _LOGGER.debug(
                "fawvw: oneapp refresh unavailable "
                "(missing refreshToken, Did or sign secret)"
            )
            return False
        try:
            data = await refresh_oneapp_access_token(
                self._session,
                self.oneapp_refresh_token,
                did=self.oneapp_did,
                secret=self.sign_secret,
            )
        except (OneAppError, aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.debug("fawvw: oneapp refresh failed: %s", err)
            return False
        access = str(data.get("accessToken") or data.get("access_token") or "")
        if not access:
            _LOGGER.debug("fawvw: oneapp refresh returned no accessToken")
            return False
        refresh = str(
            data.get("refreshToken")
            or data.get("refresh_token")
            or self.oneapp_refresh_token
        )
        self.oneapp_access_token = access
        self.oneapp_refresh_token = refresh
        if self.config_entry is not None:
            self.hass.config_entries.async_update_entry(
                self.config_entry,
                data={
                    **dict(self.config_entry.data),
                    CONF_ONAPP_ACCESS_TOKEN: access,
                    CONF_ONAPP_REFRESH_TOKEN: refresh,
                },
            )
        _LOGGER.debug("fawvw: oneapp access token refreshed")
        return True

    def _apply_oneapp_access_token(self, access: Any) -> bool:
        """应用响应头下发的新 oneapp accessToken，并合并写回条目。"""
        token = str(access or "").strip()
        if not token or token == self.oneapp_access_token:
            return False
        self.oneapp_access_token = token
        if self.config_entry is not None:
            self.hass.config_entries.async_update_entry(
                self.config_entry,
                data={
                    **dict(self.config_entry.data),
                    CONF_ONAPP_ACCESS_TOKEN: token,
                },
            )
        _LOGGER.debug("fawvw: oneapp accessToken updated from response header")
        return True

    async def _async_fetch_oneapp_position(self) -> dict[str, Any] | None:
        """实时位置：oneapp get-gps-list；失败时由调用方回退 /cf 停车位置。"""
        if not self.oneapp_access_token:
            _LOGGER.debug(
                "fawvw: oneapp accessToken not saved; "
                "falling back to /cf parking position"
            )
            return None
        exp = jwt_exp(self.oneapp_access_token)
        if exp and exp < time.time() + 120:
            if not await self._async_refresh_oneapp_access():
                _LOGGER.debug(
                    "fawvw: oneapp accessToken expired/near expiry and "
                    "refresh unavailable; falling back to /cf parking position"
                )
                return None
        token_out: dict[str, Any] = {}
        try:
            data = await get_vehicle_gps_list(
                self._session,
                self.oneapp_access_token,
                self.vin,
                did=self.oneapp_did,
                secret=self.sign_secret,
                token_out=token_out,
            )
        except OneAppError as err:
            self._apply_oneapp_access_token(token_out.get("access_token"))
            if err.status != 401 and "ACCOUNT.TOKEN" not in str(err):
                _LOGGER.debug("fawvw: oneapp gps failed: %s", err)
                return None
            if not await self._async_refresh_oneapp_access():
                _LOGGER.debug(
                    "fawvw: oneapp gps rejected (%s) and refresh unavailable; "
                    "falling back to /cf parking position",
                    err,
                )
                return None
            token_out = {}
            try:
                data = await get_vehicle_gps_list(
                    self._session,
                    self.oneapp_access_token,
                    self.vin,
                    did=self.oneapp_did,
                    secret=self.sign_secret,
                    token_out=token_out,
                )
            except (OneAppError, aiohttp.ClientError, TimeoutError) as retry_err:
                self._apply_oneapp_access_token(token_out.get("access_token"))
                _LOGGER.debug("fawvw: oneapp gps retry failed: %s", retry_err)
                return None
        except (aiohttp.ClientError, TimeoutError) as err:
            self._apply_oneapp_access_token(token_out.get("access_token"))
            _LOGGER.debug("fawvw: oneapp gps connection failed: %s", err)
            return None
        self._apply_oneapp_access_token(token_out.get("access_token"))
        position = parse_oneapp_position(data)
        if position is None:
            _LOGGER.debug(
                "fawvw: oneapp gps returned no usable coordinates; "
                "falling back to /cf parking position"
            )
        return position

    # ------------------------------------------------------------------ 轮询
    async def _async_update_data(self) -> dict[str, Any]:
        try:
            await self._async_ensure_token()
            try:
                status_payload = await get_status(
                    self._session, self.access_token, self.vin, self.mal_base
                )
            except FawvwApiError as err:
                if err.status != 401:
                    raise
                # token 失效：强制换一次再试
                await self._async_ensure_token(force=True)
                status_payload = await get_status(
                    self._session, self.access_token, self.vin, self.mal_base
                )
            status = parse_status(status_payload)

            previous_position = (self.data or {}).get("position") or self._stored_position
            position: dict[str, Any] | None = previous_position
            position_stale = False
            position_source = (
                (self.data or {}).get("position_source")
                or (previous_position or {}).get("source")
                or ""
            )
            live_position = await self._async_fetch_oneapp_position()
            if live_position:
                if _position_is_older(live_position, previous_position):
                    _LOGGER.debug(
                        "fawvw: oneapp position is older than current; "
                        "keeping last known position (%s < %s)",
                        live_position.get("ts"),
                        previous_position.get("ts"),
                    )
                else:
                    position = live_position
                    position_source = "oneapp_gps"
            else:
                try:
                    pos_payload = await get_position(
                        self._session, self.access_token, self.vin, self.mal_base
                    )
                    new_position = parse_position(pos_payload)
                    if new_position:
                        if _position_is_older(new_position, previous_position):
                            _LOGGER.debug(
                                "fawvw: /cf position is older than current; "
                                "keeping last known position (%s < %s)",
                                new_position.get("ts"),
                                previous_position.get("ts"),
                            )
                        else:
                            position = {**new_position, "source": "cf_position"}
                            position_source = "cf_position"
                    elif previous_position:
                        position_stale = True
                        _LOGGER.debug(
                            "fawvw: no position content; keeping last known position"
                        )
                except (FawvwApiError, aiohttp.ClientError, TimeoutError) as err:
                    if previous_position:
                        position_stale = True
                    _LOGGER.debug("fawvw: position failed: %s", err)

            # 健康报告失败不影响主车况；无权益/接口变化时保持上一次数据。
            health: dict[str, Any] = (self.data or {}).get("health") or {}
            try:
                health = await self._async_fetch_health()
            except FawvwApiError as err:
                if err.status == 401:
                    await self._async_ensure_token(force=True)
                    try:
                        health = await self._async_fetch_health()
                    except (FawvwApiError, aiohttp.ClientError, TimeoutError) as retry_err:
                        _LOGGER.debug("fawvw: health report failed: %s", retry_err)
                else:
                    _LOGGER.debug("fawvw: health report failed: %s", err)
            except (aiohttp.ClientError, TimeoutError) as err:
                _LOGGER.debug("fawvw: health report failed: %s", err)
        except (aiohttp.ClientError, TimeoutError) as err:
            raise UpdateFailed(f"connection error: {err}") from err
        except FawvwApiError as err:
            raise UpdateFailed(str(err)) from err

        self.last_ok_ts = time.time()
        await self._async_resolve_address(position)
        if position and (
            position != self._stored_position or self.address != self._stored_address
        ):
            self._stored_position = position
            self._stored_address = self.address
            try:
                await self._store.async_save(
                    {"position": position, "address": self.address}
                )
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("fawvw: save last location failed: %s", err)
        return {
            "status": status,
            "position": position,
            "position_stale": position_stale,
            "position_source": position_source,
            "health": health,
        }

    async def _async_fetch_health(self) -> dict[str, Any]:
        """拉 VHR 报告；userId 从 operationlist 取一次后缓存。"""
        if not self.user_id:
            self.user_id = await get_operation_user_id(
                self._session, self.access_token, self.vin, self.mal_base
            )
            if not self.user_id:
                return {}
            _LOGGER.debug("fawvw: VHR userId resolved")
        payload = await get_health_report(
            self._session, self.access_token, self.vin, self.user_id, self.mal_base
        )
        return parse_health_report(payload)
