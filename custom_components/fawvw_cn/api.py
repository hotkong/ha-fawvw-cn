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
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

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


def extract_request_id(payload: Any) -> str:
    """从 Car-Net 响应里取 requestId（兼容嵌套结构）。"""
    if isinstance(payload, dict):
        value = payload.get("requestId")
        if value not in (None, ""):
            return str(value)
        for nested in payload.values():
            found = extract_request_id(nested)
            if found:
                return found
    elif isinstance(payload, list):
        for nested in payload:
            found = extract_request_id(nested)
            if found:
                return found
    return ""


async def request_status_update(
    session: aiohttp.ClientSession,
    access_token: str,
    vin: str,
    fal_base: str = DEFAULT_FAL_BASE,
) -> dict[str, Any]:
    """请求车辆重新上报一次状态（VSR statusreport_v1）。"""
    url = f"{fal_base}/fs-car/bs/vsr/v1/VW/CN/vehicles/{vin}/requests"
    status, text = await _request(session, "POST", url, headers=_bearer(access_token))
    if status not in (200, 201, 202, 204):
        raise FawvwApiError(f"status request HTTP {status}: {text[:300]}", status)
    if not text:
        return {}
    try:
        return json.loads(text)
    except ValueError as err:
        raise FawvwApiError(f"status request bad json: {text[:200]}", status) from err


async def get_status_request_job(
    session: aiohttp.ClientSession,
    access_token: str,
    vin: str,
    request_id: str,
    fal_base: str = DEFAULT_FAL_BASE,
) -> dict[str, Any]:
    """查询 VSR 状态上报请求的 jobstatus。"""
    url = (
        f"{fal_base}/fs-car/bs/vsr/v1/VW/CN/vehicles/{vin}"
        f"/requests/{request_id}/jobstatus"
    )
    status, text = await _request(session, "GET", url, headers=_bearer(access_token))
    if status == 204:
        return {}
    if status not in (200, 201, 202):
        raise FawvwApiError(f"status request job HTTP {status}: {text[:300]}", status)
    if not text:
        return {}
    try:
        return json.loads(text)
    except ValueError as err:
        raise FawvwApiError(f"status request job bad json: {text[:200]}", status) from err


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


async def get_operation_user_id(
    session: aiohttp.ClientSession,
    access_token: str,
    vin: str,
    mal_base: str = DEFAULT_MAL_BASE,
) -> str:
    """从 rolesrights operationlist 里取账号 userId（VHR 报告接口需要）。"""
    url = f"{mal_base}/rolesrights/operationlist/v3/vehicles/{vin}"
    status, text = await _request(session, "GET", url, headers=_bearer(access_token))
    if status != 200:
        raise FawvwApiError(f"operationlist HTTP {status}: {text[:300]}", status)
    data = json.loads(text)
    return str(((data.get("operationList") or {}).get("userId")) or "")


async def get_health_report(
    session: aiohttp.ClientSession,
    access_token: str,
    vin: str,
    user_id: str,
    mal_base: str = DEFAULT_MAL_BASE,
    language: str = "zh-CN",
) -> dict[str, Any]:
    """车辆健康报告（VHR）：返回最新一份报告 / 历次报告字段。"""
    url = (
        f"{mal_base}/vehiclehealthreport/myreports/v1/vehicles/{vin}"
        f"/users/{quote(user_id, safe='')}/vehicleHealthReports/history"
    )
    headers = _bearer(access_token)
    headers["Accept-Language"] = language
    status, text = await _request(session, "GET", url, headers=headers)
    if status == 204:
        return {}
    if status != 200:
        raise FawvwApiError(f"health report HTTP {status}: {text[:300]}", status)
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
        "closure": parse_closure(raw),
        "raw": raw,
        "raw_response": payload,
    }


# ---------------------------------------------------------------------------
# 车身开闭状态（VW 原始字段 id 与物理位置）
#
# 来源：VW 车联网 status 字段定义（与 ioBroker.vw-connect 的字段表一致）。
# 状态值：open=1，locked=2，closed=3；车灯 0=unsupported，1=invalid，
# 2=off，3=left，4=right，5=both。
# ---------------------------------------------------------------------------
_DOOR_FIELDS = {
    "front_left": {
        "name": "左前门",
        "open": "0X0301040002",
        "locked": "0X0301040001",
        "safety": "0X0301040003",
    },
    "rear_left": {
        "name": "左后门",
        "open": "0X0301040005",
        "locked": "0X0301040004",
        "safety": "0X0301040006",
    },
    "front_right": {
        "name": "右前门",
        "open": "0X0301040008",
        "locked": "0X0301040007",
        "safety": "0X0301040009",
    },
    "rear_right": {
        "name": "右后门",
        "open": "0X030104000B",
        "locked": "0X030104000A",
        "safety": "0X030104000C",
    },
}

_WINDOW_FIELDS = {
    "front_left": {
        "name": "左前车窗",
        "open": "0X0301050001",
        "position": "0X0301050002",
    },
    "rear_left": {
        "name": "左后车窗",
        "open": "0X0301050003",
        "position": "0X0301050004",
    },
    "front_right": {
        "name": "右前车窗",
        "open": "0X0301050005",
        "position": "0X0301050006",
    },
    "rear_right": {
        "name": "右后车窗",
        "open": "0X0301050007",
        "position": "0X0301050008",
    },
    "sunroof": {
        "name": "天窗",
        "open": "0X030105000B",
        "position": "0X030105000C",
    },
}

_TRUNK_FIELDS = {
    "name": "后备箱",
    "open": "0X030104000E",
    "locked": "0X030104000D",
    "safety": "0X030104000F",
}

_HOOD_FIELDS = {
    "name": "前舱",
    "open": "0X0301040011",
    "locked": "0X0301040010",
    "safety": "0X0301040012",
}

_PARKING_LIGHT_FIELD = "0X0301010001"
_PARKING_LIGHT_LABELS = {
    "0": "不支持",
    "1": "无效",
    "2": "关闭",
    "3": "左侧驻车灯",
    "4": "右侧驻车灯",
    "5": "两侧驻车灯",
}


def _raw_value(raw: dict[str, Any], field_id: str) -> str | None:
    item = raw.get(field_id)
    if not isinstance(item, dict):
        return None
    value = item.get("value")
    return None if value is None else str(value)


def _open_state(raw: dict[str, Any], field_id: str) -> bool | None:
    """open=1；closed=3；2 是锁状态，不在开闭字段里推断。"""
    value = _raw_value(raw, field_id)
    if value == "1":
        return True
    if value == "3":
        return False
    return None


def _lock_state(raw: dict[str, Any], field_id: str) -> bool | None:
    item = raw.get(field_id) or {}
    text_id = str(item.get("textId") or "")
    value = str(item.get("value")) if item.get("value") is not None else None
    if text_id.endswith("unlocked"):
        return False if value == "3" else None
    if text_id.endswith("locked"):
        return True if value == "2" else None
    return None


def _position(raw: dict[str, Any], field_id: str) -> int | None:
    value = _raw_value(raw, field_id)
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _any_open_entries(entries: dict[str, dict[str, Any]]) -> bool | None:
    states = [entry.get("open") for entry in entries.values()]
    if any(state is True for state in states):
        return True
    if states and all(state is False for state in states):
        return False
    return None


def parse_closure(raw: dict[str, Any]) -> dict[str, Any]:
    """把 status.raw 里的门/窗/前舱/后备箱/车灯映射成物理位置。"""
    doors = {}
    for key, spec in _DOOR_FIELDS.items():
        open_id = spec["open"]
        locked_id = spec["locked"]
        doors[key] = {
            "name": spec["name"],
            "open": _open_state(raw, open_id),
            "locked": _lock_state(raw, locked_id),
            "raw_open": _raw_value(raw, open_id),
            "raw_locked": _raw_value(raw, locked_id),
            "text_open": (raw.get(open_id) or {}).get("textId"),
            "text_locked": (raw.get(locked_id) or {}).get("textId"),
        }

    windows = {}
    for key, spec in _WINDOW_FIELDS.items():
        open_id = spec["open"]
        position_id = spec["position"]
        windows[key] = {
            "name": spec["name"],
            "open": _open_state(raw, open_id),
            "position": _position(raw, position_id),
            "raw_open": _raw_value(raw, open_id),
            "raw_position": _raw_value(raw, position_id),
            "text_open": (raw.get(open_id) or {}).get("textId"),
        }

    def lid(spec: dict[str, str]) -> dict[str, Any]:
        return {
            "name": spec["name"],
            "open": _open_state(raw, spec["open"]),
            "locked": _lock_state(raw, spec["locked"]),
            "raw_open": _raw_value(raw, spec["open"]),
            "raw_locked": _raw_value(raw, spec["locked"]),
            "text_open": (raw.get(spec["open"]) or {}).get("textId"),
            "text_locked": (raw.get(spec["locked"]) or {}).get("textId"),
        }

    hood = lid(_HOOD_FIELDS)
    trunk = lid(_TRUNK_FIELDS)

    light_value = _raw_value(raw, _PARKING_LIGHT_FIELD)
    light_on: bool | None
    if light_value == "2":
        light_on = False
    elif light_value in ("3", "4", "5"):
        light_on = True
    else:
        light_on = None
    lights = {
        "name": "车灯",
        "on": light_on,
        "raw": light_value,
        "label": _PARKING_LIGHT_LABELS.get(light_value or ""),
    }

    doors_open = _any_open_entries(doors)
    windows_open = _any_open_entries(windows)
    states = [
        doors_open,
        windows_open,
        hood["open"],
        trunk["open"],
        windows["sunroof"]["open"],
        light_on,
    ]
    if any(state is True for state in states):
        summary = "未关闭"
        all_closed = False
    elif all(state is False for state in states):
        summary = "正常关闭"
        all_closed = True
    else:
        summary = "未知"
        all_closed = None

    return {
        "doors": doors,
        "windows": windows,
        "hood": hood,
        "trunk": trunk,
        "sunroof": windows["sunroof"],
        "lights": lights,
        "doors_open": doors_open,
        "windows_open": windows_open,
        "summary": summary,
        "all_closed": all_closed,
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


def parse_oneapp_position(data: dict[str, Any]) -> dict[str, Any] | None:
    """oneapp get-gps-list 的 data -> HA 用的 WGS-84 位置。

    该接口返回的是 GCJ-02（高德体系，和 App 地图一致），这里与
    `/cf` 停车位置一样转成 WGS-84；原始坐标保留在 gcj02_* 属性。
    """
    if not isinstance(data, dict):
        return None
    try:
        lat_gcj = float(data.get("latitude"))
        lon_gcj = float(data.get("longitude"))
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat_gcj <= 90 and -180 <= lon_gcj <= 180):
        return None
    lat, lon = gcj02_to_wgs84(lat_gcj, lon_gcj)
    ts = None
    collect = data.get("collectTime")
    if collect is not None:
        try:
            ts = (
                datetime.fromtimestamp(int(collect) / 1000, tz=timezone.utc)
                .isoformat()
                .replace("+00:00", "Z")
            )
        except (TypeError, ValueError, OSError, OverflowError):
            ts = None
    return {
        "latitude": round(lat, 6),
        "longitude": round(lon, 6),
        "gcj02_latitude": round(lat_gcj, 6),
        "gcj02_longitude": round(lon_gcj, 6),
        "ts": ts,
        "collect_time": collect,
        "speed": data.get("speed"),
        "driving_status": data.get("drivingStatus"),
        "polling_time": data.get("pollingTime"),
        "source": "oneapp_gps",
    }


# ---------------------------------------------------------------------------
# 车辆健康报告（VHR）
# ---------------------------------------------------------------------------
_HEALTH_SYSTEM_KEYS = ("engine", "brake", "tire", "lighting", "assistance", "comfort")

# 已从 App 的错误码表/预警文案确认的常见预警 → 系统映射。
# 未收录的预警仍会进入 warnings / 告警数，只是不会把某个系统标成异常。
_WARNING_CATEGORY_BY_CODE = {
    "A244": "tire",
    "A245": "tire",
    "A246": "tire",
    "A247": "tire",
    "A248": "tire",
    "A52B": "tire",
    "A52C": "tire",
    "A52E": "tire",
    "A308": "lighting",
    "A309": "lighting",
}

# 具体告警名的中文映射（code -> 文本）。未收录时回退显示原始 code。
_WARNING_LABELS: dict[str, str] = {}

_WARNING_CATEGORY_LABELS = {
    "engine": "动力系统",
    "brake": "刹车系统",
    "tire": "轮胎",
    "lighting": "车灯",
    "assistance": "辅助系统",
    "comfort": "舒适系统",
    "other": "未归类",
}


def _parse_utc(value: Any) -> datetime | None:
    """解析 VHR 的 UTC 时间（Z 结尾或没有时区都按 UTC 处理）。"""
    if not value:
        return None
    try:
        text = str(value).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def _warning_code(text_id: Any) -> str:
    """warning.msgA244 / warning.A244 -> A244。"""
    raw = str(text_id or "").rsplit(".", 1)[-1].upper()
    if raw.startswith("MSG"):
        raw = raw[3:]
    return raw


def parse_health_report(payload: dict[str, Any]) -> dict[str, Any]:
    """把 VHR history 响应解析成集成用的扁平数据。

    App 的 HealthReportsActivity 会调用 SDK 的 getCarHealthReport，
    展示 reportDate / warnings / 6 个 WarningCategory。这里只依赖
    服务端字段；App 的「立即检测」按钮实测只是重新拉这份数据。
    """
    vehicle_data = payload.get("vehicleData") or {}
    data_list = vehicle_data.get("dataList") or {}
    if isinstance(data_list, dict):
        datas = data_list.get("data")
    else:
        datas = data_list
    if isinstance(datas, dict):
        datas = [datas]
    if not isinstance(datas, list):
        datas = []

    fields: list[dict[str, Any]] = []
    for item in datas:
        if isinstance(item, dict):
            fields.extend(item.get("field") or [])

    non_warning = [
        f for f in fields if not str(f.get("textId") or "").startswith("warning.")
    ]
    warning_fields = [
        f for f in fields if str(f.get("textId") or "").startswith("warning.")
    ]

    # 报告时间 = 非 warning 字段里最新的“车辆发出时间”；与 App 日志一致。
    report_dts = [
        dt
        for dt in (_parse_utc(f.get("tsCarSentUtc")) for f in non_warning)
        if dt is not None
    ]
    report_dt = max(report_dts) if report_dts else None

    def num(fid: str) -> float | None:
        for f in non_warning:
            if str(f.get("id") or "").upper() == fid:
                try:
                    return float(f.get("value"))
                except (TypeError, ValueError):
                    return None
        return None

    raw_warnings: list[dict[str, Any]] = []
    for f in warning_fields:
        text_id = str(f.get("textId") or "")
        code = _warning_code(text_id)
        category = str(f.get("category") or _WARNING_CATEGORY_BY_CODE.get(code) or "other").lower()
        raw_warnings.append(
            {
                "id": f.get("id"),
                "text_id": text_id,
                "code": code,
                "category": category,
                "category_label": _WARNING_CATEGORY_LABELS.get(category, "未归类"),
                "label": _WARNING_LABELS.get(code) or code,
                "ts": f.get("tsCarSentUtc") or f.get("tsCarSent"),
                "pic_id": f.get("picId"),
            }
        )

    # 与 App 观测一致：报告快照之前的旧 warning 不算当前告警。
    active_warnings: list[dict[str, Any]] = []
    for warning in raw_warnings:
        warn_dt = _parse_utc(warning.get("ts"))
        if report_dt is None or warn_dt is None or warn_dt >= report_dt:
            active_warnings.append(warning)

    systems = {key: "正常" for key in _HEALTH_SYSTEM_KEYS}
    for warning in active_warnings:
        category = warning.get("category")
        if category in systems:
            systems[category] = "异常"

    warning_count = len(active_warnings)
    if warning_count:
        # App 的扣分公式未恢复；用户要求不做评分适配，告警时评分留空。
        score = None
        shown = "、".join(
            f"{w.get('label') or w.get('code') or '未知告警'}"
            f"（{w.get('category_label') or '未归类'}）"
            for w in active_warnings[:3]
        )
        if warning_count > 3:
            shown += " 等"
        summary = f"发现 {warning_count} 项告警：{shown}"
    else:
        score = 100
        summary = "车况一切正常，请继续保持"

    return {
        "report_time": report_dt.isoformat().replace("+00:00", "Z") if report_dt else None,
        "warnings": active_warnings,
        "raw_warning_count": len(raw_warnings),
        "warning_count": warning_count,
        "score": score,
        "summary": summary,
        "systems": systems,
        "mileage": num("0X0101010002"),
        "oil_service_km": (
            -num("0X0203010001") if num("0X0203010001") is not None else None
        ),
        "oil_service_days": (
            -num("0X0203010002") if num("0X0203010002") is not None else None
        ),
        "inspection_km": (
            -num("0X0203010003") if num("0X0203010003") is not None else None
        ),
        "inspection_days": (
            -num("0X0203010004") if num("0X0203010004") is not None else None
        ),
    }


def now_expiry(response: dict[str, Any]) -> float:
    """由换票响应算出 access_token 过期时间戳。"""
    expires = int(response.get("expires_in") or 3600)
    return time.time() + expires
