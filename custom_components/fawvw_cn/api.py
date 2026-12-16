"""Async API client for 一汽大众（FAW-VW）车联网。

2026-12-14 实机验证（详见集成文档 02-接口与签名.md）:

  idToken -> mbboauth (scope t2_fawvw:fal) -> access_token(1h) + refresh_token
  access_token -> mal-3a /api/bs/vsr/v1/vehicles/{vin}/status
               -> mal-3a /api/bs/cf/v1/vehicles/{vin}/position
"""

from __future__ import annotations

import base64
import gzip
import json
import logging
import math
import time
from typing import Any

import aiohttp

from .const import (
    APP_NAME,
    APP_VERSION,
    DEFAULT_FAL_BASE,
    DEFAULT_MAL_BASE,
    MBB_OAUTH_URL,
    MBB_SCOPE,
    USER_AGENT,
)

_LOGGER = logging.getLogger(__name__)


class FawvwApiError(Exception):
    """HTTP/业务错误（带 status 方便判断 401）。"""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def jwt_exp(token: str) -> int:
    """读 JWT 的 exp；解析失败返回 0。"""
    try:
        p = token.split(".")[1]
        p += "=" * (-len(p) % 4)
        return int(json.loads(base64.urlsafe_b64decode(p)).get("exp", 0))
    except Exception:  # noqa: BLE001
        return 0


async def _request(
    session: aiohttp.ClientSession,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    form: dict[str, str] | None = None,
    timeout: int = 25,
) -> tuple[int, str]:
    kwargs: dict[str, Any] = {
        "headers": headers or {},
        "timeout": aiohttp.ClientTimeout(total=timeout),
    }
    if form is not None:
        kwargs["data"] = form
    async with session.request(method, url, **kwargs) as resp:
        raw = await resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            try:
                raw = gzip.decompress(raw)
            except Exception:  # noqa: BLE001
                pass
        return resp.status, raw.decode("utf-8", "replace")


def _token_headers(client_id: str) -> dict[str, str]:
    return {
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
        "X-Client-Id": client_id,
    }


async def exchange_id_token(
    session: aiohttp.ClientSession,
    id_token: str,
    client_id: str,
) -> dict[str, Any]:
    """idToken -> {access_token, refresh_token, expires_in, ...}。"""
    status, text = await _request(
        session,
        "POST",
        MBB_OAUTH_URL,
        headers=_token_headers(client_id),
        form={"grant_type": "id_token", "token": id_token.strip(), "scope": MBB_SCOPE},
    )
    if status != 200:
        raise FawvwApiError(f"exchange HTTP {status}: {text[:300]}", status)
    return json.loads(text)


async def refresh_access(
    session: aiohttp.ClientSession,
    refresh_token: str,
    client_id: str,
) -> dict[str, Any]:
    status, text = await _request(
        session,
        "POST",
        MBB_OAUTH_URL,
        headers=_token_headers(client_id),
        form={"grant_type": "refresh_token", "refresh_token": refresh_token.strip(), "scope": MBB_SCOPE},
    )
    if status != 200:
        raise FawvwApiError(f"refresh HTTP {status}: {text[:300]}", status)
    return json.loads(text)


def _bearer(access_token: str) -> dict[str, str]:
    """MAL 请求头（缺 X-App-Name 会被拒绝）。"""
    return {
        "Authorization": "Bearer " + access_token,
        "Accept": "application/json",
        "X-App-Name": APP_NAME,
        "X-App-Version": APP_VERSION,
        "Accept-Encoding": "gzip",
        "User-Agent": USER_AGENT,
    }


async def get_vehicles(
    session: aiohttp.ClientSession,
    access_token: str,
    fal_base: str = DEFAULT_FAL_BASE,
) -> list[str]:
    url = f"{fal_base}/fs-car/usermanagement/users/v1/VW/CN/vehicles"
    status, text = await _request(session, "GET", url, headers=_bearer(access_token))
    if status != 200:
        raise FawvwApiError(f"vehicles HTTP {status}: {text[:200]}", status)
    data = json.loads(text)
    return list((data.get("userVehicles") or {}).get("vehicle") or [])


async def get_status(
    session: aiohttp.ClientSession,
    access_token: str,
    vin: str,
    mal_base: str = DEFAULT_MAL_BASE,
) -> dict[str, Any]:
    url = f"{mal_base}/bs/vsr/v1/vehicles/{vin}/status"
    status, text = await _request(session, "GET", url, headers=_bearer(access_token))
    if status != 200:
        raise FawvwApiError(f"status HTTP {status}: {text[:300]}", status)
    return json.loads(text)


async def get_position(
    session: aiohttp.ClientSession,
    access_token: str,
    vin: str,
    mal_base: str = DEFAULT_MAL_BASE,
) -> dict[str, Any]:
    url = f"{mal_base}/bs/cf/v1/vehicles/{vin}/position"
    status, text = await _request(session, "GET", url, headers=_bearer(access_token))
    # 204 = 本轮没有位置内容（车辆休眠/未定位等），不是鉴权或网络错误。
    if status == 204:
        return {}
    if status != 200:
        raise FawvwApiError(f"position HTTP {status}: {text[:300]}", status)
    return json.loads(text)


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------
def parse_status(payload: dict[str, Any]) -> dict[str, Any]:
    """StoredVehicleDataResponse -> 扁平 dict（含常用语义字段 + raw）。"""
    resp = payload.get("StoredVehicleDataResponse") or {}
    groups = ((resp.get("vehicleData") or {}).get("data")) or []
    raw: dict[str, dict[str, Any]] = {}
    received_times: list[str] = []
    sent_times: list[str] = []
    for g in groups:
        for f in g.get("field") or []:
            text_id = str(f.get("textId") or "")
            if not text_id.startswith("warning."):
                received = f.get("tsTssReceivedUtc")
                sent = f.get("tsCarSentUtc")
                if received:
                    received_times.append(str(received))
                if sent:
                    sent_times.append(str(sent))
            raw[str(f.get("id") or "").upper()] = {
                "value": f.get("value"),
                "textId": f.get("textId"),
                "unit": f.get("unit"),
                "ts": f.get("tsCarSentUtc"),
                "ts_received": f.get("tsTssReceivedUtc"),
            }

    def v(fid: str):
        item = raw.get(fid)
        return None if item is None else item.get("value")

    def num(fid: str) -> float | None:
        try:
            return float(v(fid))
        except (TypeError, ValueError):
            return None

    def remaining_to_due(fid: str) -> float | None:
        """API 给的是“剩余量取负”，取反后：未到期为正，真正超期才为负。"""
        value = num(fid)
        return None if value is None else -value

    temp_raw = num("0X0301020001")
    return {
        "vin": resp.get("vin"),
        "mileage": num("0X0101010002"),
        "fuel_level": num("0X030103000A"),
        "range_primary": num("0X0301030005"),
        "range_combined": num("0X0301030006"),
        "outside_temp_c": round(temp_raw / 10 - 273.15, 1) if temp_raw is not None else None,
        "oil_service_km": remaining_to_due("0X0203010001"),
        "oil_service_days": remaining_to_due("0X0203010002"),
        "inspection_km": remaining_to_due("0X0203010003"),
        "inspection_days": remaining_to_due("0X0203010004"),
        "engine_type_primary": v("0X0301030007"),
        "engine_type_secondary": v("0X0301030009"),
        "parking_brake": v("0X0301030001"),
        "speed": num("0X0301030004"),
        "oil_level_pct": num("0X0204040003"),
        "oil_level_l": num("0X0204040001"),
        # “数据更新”= 云端收到主车况快照的时间（排除 warning 事件字段）。
        # 不是 HA 轮询时间，也不绑定某个具体字段；缺接收时间时退回车辆发出时间。
        "last_update": (
            max(received_times)
            if received_times
            else (max(sent_times) if sent_times else None)
        ),
        "raw": raw,
    }


_GCJ_A = 6378245.0
_GCJ_EE = 0.00669342162296594323


def _gcj_dlat(x: float, y: float) -> float:
    ret = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (160.0 * math.sin(y / 12.0 * math.pi) + 320.0 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
    return ret


def _gcj_dlon(x: float, y: float) -> float:
    ret = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
    return ret


def wgs84_to_gcj02(lat: float, lon: float) -> tuple[float, float]:
    """WGS-84 → GCJ-02（火星坐标）。"""
    dlat = _gcj_dlat(lon - 105.0, lat - 35.0)
    dlon = _gcj_dlon(lon - 105.0, lat - 35.0)
    radlat = lat / 180.0 * math.pi
    magic = math.sin(radlat)
    magic = 1 - _GCJ_EE * magic * magic
    sqrtmagic = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((_GCJ_A * (1 - _GCJ_EE)) / (magic * sqrtmagic) * math.pi)
    dlon = (dlon * 180.0) / (_GCJ_A / sqrtmagic * math.cos(radlat) * math.pi)
    return lat + dlat, lon + dlon


def gcj02_to_wgs84(lat: float, lon: float) -> tuple[float, float]:
    """GCJ-02 → WGS-84（迭代反算，误差 < 1e-7 度）。"""
    wlat, wlon = lat, lon
    for _ in range(10):
        glat, glon = wgs84_to_gcj02(wlat, wlon)
        wlat += lat - glat
        wlon += lon - glon
    return wlat, wlon


def parse_position(payload: dict[str, Any]) -> dict[str, Any] | None:
    """findCarResponse -> {latitude, longitude, ...}（值 /1e6）。

    接口返回 GCJ-02（火星坐标，高德体系）；HA 原生地图按 WGS-84 画，这里转成 WGS-84。
    """
    pos = ((payload.get("findCarResponse") or {}).get("Position")) or {}
    coord = pos.get("carCoordinate") or {}
    try:
        lat_gcj = float(coord.get("latitude")) / 1_000_000
        lon_gcj = float(coord.get("longitude")) / 1_000_000
    except (TypeError, ValueError):
        return None
    lat, lon = gcj02_to_wgs84(lat_gcj, lon_gcj)
    return {
        "latitude": round(lat, 6),
        "longitude": round(lon, 6),
        "gcj02_latitude": round(lat_gcj, 6),
        "gcj02_longitude": round(lon_gcj, 6),
        "ts": pos.get("timestampCarSentUTC") or pos.get("timestampCarSent"),
    }


def now_expiry(response: dict[str, Any]) -> float:
    """由换票响应算出 access_token 过期时间戳。"""
    expires = int(response.get("expires_in") or 3600)
    return time.time() + expires
