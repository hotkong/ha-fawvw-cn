"""Constants for the FAW-Volkswagen (一汽大众) integration.

2026-12-14 实机验证通过的接口面（详见集成文档 02-接口与签名.md）。
"""

from __future__ import annotations

DOMAIN = "fawvw_cn"
MANUFACTURER = "一汽大众"

# ---------------------------------------------------------------------------
# 鉴权 / 接口
# ---------------------------------------------------------------------------
MBB_OAUTH_URL = "https://mbboauth-1d.prd.cn.vwg-connect.cn/mbbcoauth/mobile/oauth2/v1/token"
DEFAULT_CLIENT_ID = "098666bd-22d8-4a31-bed6-fc2fa53641ea"
DEFAULT_MAL_BASE = "https://mal-3a.prd.cn.dp.vwg-connect.cn/api"
DEFAULT_FAL_BASE = "https://fal-3a.prd.cn.dp.vwg-connect.cn"
MBB_SCOPE = "t2_fawvw:fal"

APP_NAME = "FawApp"
APP_VERSION = "4.29.0"
USER_AGENT = "okhttp/4.12.0"

# oneapp-api（登录 / 验证码接口，带 x-fawvw-sign 签名）
ONAPP_BASE = "https://oneapp-api.faw-vw.com"

# ---------------------------------------------------------------------------
# 配置项
# ---------------------------------------------------------------------------
CONF_VIN = "vin"
CONF_CLIENT_ID = "client_id"
CONF_SIGN_SECRET = "sign_secret"
CONF_VRF_KEY = "vrf_key"
CONF_DID = "did"
CONF_ONAPP_ACCESS_TOKEN = "oneapp_access_token"
CONF_ONAPP_REFRESH_TOKEN = "oneapp_refresh_token"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_GEOCODE_PROVIDER = "geocode_provider"
CONF_AMAP_KEY = "amap_key"
GEOCODE_PROVIDERS = ["auto", "amap", "osm", "none"]
DEFAULT_GEOCODE_PROVIDER = "auto"

DEFAULT_SCAN_INTERVAL = 300
MIN_SCAN_INTERVAL = 60

# ---------------------------------------------------------------------------
# 车况字段 id（StoredVehicleDataResponse 里的 id）
# ---------------------------------------------------------------------------
FIELD_MILEAGE = "0X0101010002"
FIELD_OUTSIDE_TEMP = "0X0301020001"   # dK -> °C = v/10 - 273.15
FIELD_PARKING_BRAKE = "0X0301030001"
FIELD_SPEED = "0X0301030004"
FIELD_RANGE_PRIMARY = "0X0301030005"
FIELD_RANGE_COMBINED = "0X0301030006"
FIELD_ENGINE_PRIMARY = "0X0301030007"
FIELD_ENGINE_SECONDARY = "0X0301030009"
FIELD_FUEL_LEVEL = "0X030103000A"
FIELD_OIL_SERVICE_KM = "0X0203010001"
FIELD_OIL_SERVICE_DAYS = "0X0203010002"
FIELD_INSPECTION_KM = "0X0203010003"
FIELD_INSPECTION_DAYS = "0X0203010004"
FIELD_OIL_LEVEL_PCT = "0X0204040003"
FIELD_OIL_LEVEL_L = "0X0204040001"

# vehicle status 的 textId（自解释），用于原始状态传感器
# 全部字段都在 coordinator 里保留为 status["raw"]

# ---------------------------------------------------------------------------
# 传感器：key -> (显示名, 单位, device_class, state_class, icon)
# ---------------------------------------------------------------------------
SENSORS: dict[str, dict] = {
    "mileage": {
        "name": "里程·总里程",
        "unit": "km",
        "device_class": "distance",
        "state_class": "total_increasing",
        "icon": "mdi:car",
    },
    "fuel_level": {
        "name": "能耗·剩余油量",
        "unit": "%",
        "device_class": None,
        "state_class": "measurement",
        "icon": "mdi:gas-station",
    },
    "range_primary": {
        "name": "能耗·续航",
        "unit": "km",
        "device_class": "distance",
        "state_class": "measurement",
        "icon": "mdi:map-marker-distance",
    },
    "outside_temp_c": {
        "name": "车况·车外温度",
        "unit": "°C",
        "device_class": "temperature",
        "state_class": "measurement",
        "icon": "mdi:thermometer",
    },
    "oil_service_km": {
        "name": "养护·机油剩余里程",
        "unit": "km",
        "device_class": None,
        "state_class": "measurement",
        "icon": "mdi:oil",
    },
    "oil_service_days": {
        "name": "养护·机油剩余天数",
        "unit": "d",
        "device_class": None,
        "state_class": "measurement",
        "icon": "mdi:calendar-clock",
    },
    "inspection_km": {
        "name": "养护·检查剩余里程",
        "unit": "km",
        "device_class": None,
        "state_class": "measurement",
        "icon": "mdi:wrench-clock",
    },
    "inspection_days": {
        "name": "养护·检查剩余天数",
        "unit": "d",
        "device_class": None,
        "state_class": "measurement",
        "icon": "mdi:calendar-clock",
    },
    "range_combined": {
        "name": "能耗·综合续航",
        "unit": "km",
        "device_class": "distance",
        "state_class": "measurement",
        "icon": "mdi:map-marker-distance",
    },
    "oil_level_pct": {
        "name": "车况·机油液位",
        "unit": "%",
        "device_class": None,
        "state_class": "measurement",
        "icon": "mdi:oil-level",
    },
    "oil_level_l": {
        "name": "车况·机油量",
        "unit": "L",
        "device_class": None,
        "state_class": "measurement",
        "icon": "mdi:oil",
    },
    "speed": {
        "name": "车况·车速",
        "unit": "km/h",
        "device_class": "speed",
        "state_class": "measurement",
        "icon": "mdi:speedometer",
    },
}

# ---------------------------------------------------------------------------
# 车辆健康报告（VHR）的 6 个系统
# 对应 App 的「车辆健康报告」页：动力/刹车/轮胎/车灯/辅助/舒适
# ---------------------------------------------------------------------------
HEALTH_SYSTEMS: dict[str, dict] = {
    "engine": {"name": "健康·动力系统", "icon": "mdi:engine"},
    "brake": {"name": "健康·刹车系统", "icon": "mdi:car-brake-hold"},
    "tire": {"name": "健康·轮胎系统", "icon": "mdi:tire"},
    "lighting": {"name": "健康·车灯系统", "icon": "mdi:car-light-high"},
    "assistance": {"name": "健康·辅助系统", "icon": "mdi:car-cruise-control"},
    "comfort": {"name": "健康·舒适系统", "icon": "mdi:car-seat"},
}

# 车身开闭状态（对应 App 爱车页「正常关闭」弹层）
CLOSURE_SENSORS: dict[str, dict] = {
    "doors": {
        "name": "车身·车门",
        "device_class": "door",
        "icon": "mdi:car-door",
    },
    "hood": {
        "name": "车身·前舱",
        "device_class": "opening",
        "icon": "mdi:engine",
    },
    "trunk": {
        "name": "车身·后备箱",
        "device_class": "opening",
        "icon": "mdi:car-back",
    },
    "lights": {
        "name": "车身·车灯",
        "device_class": "problem",
        "icon": "mdi:car-light-high",
    },
    "windows": {
        "name": "车身·车窗",
        "device_class": "window",
        "icon": "mdi:car-windshield",
    },
    "sunroof": {
        "name": "车身·天窗",
        "device_class": "opening",
        "icon": "mdi:window-closed-variant",
    },
}

# 车门/侧车窗明细（来自 closure.doors / closure.windows 的每个条目）
CLOSURE_DETAIL_SENSORS: dict[str, dict[str, dict]] = {
    "doors": {
        "front_left": {
            "name": "车门·左前",
            "device_class": "door",
            "icon": "mdi:car-door",
        },
        "rear_left": {
            "name": "车门·左后",
            "device_class": "door",
            "icon": "mdi:car-door",
        },
        "front_right": {
            "name": "车门·右前",
            "device_class": "door",
            "icon": "mdi:car-door",
        },
        "rear_right": {
            "name": "车门·右后",
            "device_class": "door",
            "icon": "mdi:car-door",
        },
    },
    "windows": {
        "front_left": {
            "name": "车窗·左前",
            "device_class": "window",
            "icon": "mdi:car-windshield",
        },
        "rear_left": {
            "name": "车窗·左后",
            "device_class": "window",
            "icon": "mdi:car-windshield",
        },
        "front_right": {
            "name": "车窗·右前",
            "device_class": "window",
            "icon": "mdi:car-windshield",
        },
        "rear_right": {
            "name": "车窗·右后",
            "device_class": "window",
            "icon": "mdi:car-windshield",
        },
    },
}
