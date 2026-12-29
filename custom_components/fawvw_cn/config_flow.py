"""Config flow：手机号 + 短信验证码，一步接入；支持过期后重新认证（reauth）。

两种取码方式（同一个表单）：
  - 默认（App 取码）：在官方 App 里点「获取验证码」，把收到的验证码填进表单 → 直接登录。
  - 可选（集成发码）：在「高级」里填 **VRF 私钥**、验证码留空 → 提交后集成自己发短信，
    下一步再填验证码。

之后：
  POST /account/login/loginByVerificationCode/v1 → accessToken
  → GET /account/token/getIdToken/v1 → idToken
  → mbboauth grant_type=id_token → MBB refresh_token
  → 取车辆/校验 status → 写 config entry

如果已有条目，重新填写会**就地更新**（不报 already_configured）。
refresh_token 过期时 coordinator 抛 ConfigEntryAuthFailed，HA 会自动进入 reauth 流程。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult, section
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import (
    FawvwApiError,
    exchange_id_token,
    get_status,
    get_vehicles,
)
from .const import (
    CONF_AMAP_KEY,
    CONF_CLIENT_ID,
    CONF_DID,
    CONF_GEOCODE_PROVIDER,
    CONF_ONAPP_ACCESS_TOKEN,
    CONF_ONAPP_REFRESH_TOKEN,
    CONF_SCAN_INTERVAL,
    CONF_SIGN_SECRET,
    CONF_VRF_KEY,
    DEFAULT_CLIENT_ID,
    DEFAULT_FAL_BASE,
    DEFAULT_GEOCODE_PROVIDER,
    DEFAULT_MAL_BASE,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    GEOCODE_PROVIDERS,
    MIN_SCAN_INTERVAL,
)
from .oneapp import (
    OneAppError,
    get_id_token,
    login_by_verification_code,
    send_verification_code,
)

try:
    # 仅本机存在、不入库：兼容 0.2.0 之前的旧条目（当时签名密钥/Did 是内置的）。
    from ._legacy_defaults import LEGACY_DID, LEGACY_SIGN_SECRET
except ImportError:
    LEGACY_DID = ""
    LEGACY_SIGN_SECRET = ""

_LOGGER = logging.getLogger(__name__)

_SECTION_ACCOUNT = "account"
_SECTION_ADVANCED = "advanced"


def _flatten(user_input: dict[str, Any]) -> dict[str, Any]:
    """把 section 的嵌套输入拍平（兼容 HA 给的扁平结构）。"""
    if not any(isinstance(value, dict) for value in user_input.values()):
        return dict(user_input)
    flat: dict[str, Any] = {}
    for value in user_input.values():
        if isinstance(value, dict):
            flat.update(value)
    return flat


def _generate_did() -> str:
    return f"VW_APP_HA_{uuid.uuid4().hex[:16]}_Android12_4.29.0"


def _oneapp_detail(err: OneAppError) -> str:
    """取 OneAppError 的响应细节，避免把请求路径当成错误关键词。"""
    message = str(err)
    if "HTTP" in message:
        message = message.split("HTTP", 1)[1]
    return message.lower()


def _login_error_key(err: OneAppError) -> str:
    """把验证码登录接口错误分成可操作的类别。"""
    detail = _oneapp_detail(err)
    status = getattr(err, "status", None)
    if status == 429 or any(
        token in detail for token in ("too many", "rate limit", "频繁", "次数过多")
    ):
        return "rate_limited"
    if status is not None and status >= 500:
        return "upstream_error"
    if any(
        token in detail
        for token in ("oap_gateway_error.0010", "nonce", "签名", "signature")
    ):
        return "signature_failed"
    if any(token in detail for token in ("验证码", "verification code", "sms code")):
        return "invalid_code"
    return "login_failed"


def _mbb_error_key(err: FawvwApiError) -> str:
    """区分 MBB 未知账号和其他换票错误。"""
    if "unknown user" in str(err).lower():
        return "unknown_user"
    return "mbb_exchange_failed"


def _status_error_key(err: FawvwApiError) -> str:
    """区分车联网服务/许可不可用与其它车况接口错误。"""
    detail = str(err).lower()
    if any(
        token in detail
        for token in (
            "unknownservice",
            "unauthorizednolicense",
            "no valid and activated license",
            "statusreport_v1",
        )
    ):
        return "service_unavailable"
    return "cannot_connect"


def _login_log_level(key: str) -> int:
    """验证码错误/限流保持 warning；其余登录阻塞用 error 便于默认日志级别看到。"""
    return logging.WARNING if key in ("invalid_code", "rate_limited") else logging.ERROR


def _user_schema(defaults: dict[str, Any] | None = None) -> vol.Schema:
    """单屏表单：account 只放登录信息；签名参数等放 Advanced。

    Client ID 是 App 4.29.0 的全局固定值，使用 const.DEFAULT_CLIENT_ID，
    不再出现在表单里。签名密钥只在添加时填一次，reauth 不再要求。
    """
    values = defaults or {}
    return vol.Schema(
        {
            vol.Required(_SECTION_ACCOUNT): section(
                vol.Schema(
                    {
                        vol.Required(
                            "mobile", default=str(values.get("mobile") or "")
                        ): str,
                        vol.Optional(
                            "verification_code",
                            default=str(values.get("verification_code") or ""),
                        ): str,
                    }
                )
            ),
            vol.Optional(_SECTION_ADVANCED): section(
                vol.Schema(
                    {
                        vol.Required(
                            CONF_SIGN_SECRET,
                            default=str(values.get(CONF_SIGN_SECRET) or ""),
                        ): str,
                        vol.Optional(
                            "vin", default=str(values.get("vin") or "")
                        ): str,
                        vol.Optional(
                            CONF_DID, default=str(values.get(CONF_DID) or "")
                        ): str,
                        vol.Optional(
                            CONF_VRF_KEY,
                            default=str(values.get(CONF_VRF_KEY) or ""),
                        ): str,
                        vol.Optional(
                            CONF_SCAN_INTERVAL,
                            default=values.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
                        ): vol.All(int, vol.Range(min=MIN_SCAN_INTERVAL, max=3600)),
                    }
                ),
                {"collapsed": True},
            ),
        }
    )


def _verify_schema() -> vol.Schema:
    """集成发码后的第 2 步：短信验证码。"""
    return vol.Schema({vol.Required("verification_code"): str})


def _reauth_schema(
    entry_data: dict[str, Any],
    overrides: dict[str, Any] | None = None,
) -> vol.Schema:
    """重新认证：手机号 + 验证码，协议参数放在可展开的高级里。

    默认沿用条目里的 Client ID / 签名密钥 / Did / VRF / VIN / 轮询间隔；
    登录失败回到本表单时，允许在现场修正 Did 和签名密钥。
    """
    values = {**entry_data, **(overrides or {})}
    has_vrf = bool(str(entry_data.get(CONF_VRF_KEY) or "").strip())
    fields: dict[Any, Any] = {
        vol.Required("mobile", default=str(values.get("mobile") or "")): str,
    }
    if has_vrf:
        # 已有 VRF 私钥：验证码可以留空，提交后由集成自动发送。
        fields[
            vol.Optional(
                "verification_code",
                default=str(values.get("verification_code") or ""),
            )
        ] = str
    else:
        # 没有 VRF：验证码必填，避免用户留空提交后才收到错误。
        fields[vol.Required("verification_code")] = str

    stored_secret = str(
        entry_data.get(CONF_SIGN_SECRET) or LEGACY_SIGN_SECRET
    ).strip()
    advanced: dict[Any, Any] = {
        vol.Optional(
            CONF_DID,
            default=str(
                values.get(CONF_DID) or entry_data.get(CONF_DID) or LEGACY_DID or ""
            ),
        ): str,
    }
    if stored_secret:
        # 留空 = 沿用条目中保存的签名密钥；填写 = 本次替换。
        advanced[vol.Optional(CONF_SIGN_SECRET, default="")] = str
    else:
        advanced[
            vol.Required(
                CONF_SIGN_SECRET,
                default=str(values.get(CONF_SIGN_SECRET) or ""),
            )
        ] = str

    return vol.Schema(
        {
            vol.Required(_SECTION_ACCOUNT): section(vol.Schema(fields)),
            vol.Optional(_SECTION_ADVANCED): section(
                vol.Schema(advanced), {"collapsed": True}
            ),
        }
    )


def _reauth_verify_schema() -> vol.Schema:
    return vol.Schema({vol.Required("verification_code"): str})


class FawvwConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        super().__init__()
        self._mobile = ""
        self._flat: dict[str, Any] = {}
        self._auto_sent = False

    # ------------------------------------------------------------------ 首次配置
    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            flat = _flatten(user_input)
            mobile = str(flat.get("mobile") or "").strip()
            self._mobile = mobile
            self._flat = dict(flat)
            client_id = DEFAULT_CLIENT_ID
            sign_secret = str(flat.get(CONF_SIGN_SECRET) or "").strip()
            vrf_key = str(flat.get(CONF_VRF_KEY) or "").strip()
            code = str(flat.get("verification_code") or "").strip()
            if not mobile:
                errors["base"] = "need_mobile"
            elif not sign_secret:
                errors["base"] = "missing_settings"
            elif not code and not vrf_key:
                # 既没有 App 里取到的验证码，也没有 VRF 私钥
                errors["base"] = "need_code_or_vrf_key"
            else:
                did = str(flat.get(CONF_DID) or "").strip() or _generate_did()
                flat[CONF_DID] = did
                flat[CONF_VRF_KEY] = vrf_key
                flat[CONF_CLIENT_ID] = client_id
                self._mobile = mobile
                self._flat = flat
                if code:
                    # 原流程（App 取码）：直接登录
                    self._auto_sent = False
                    return await self.async_step_verify({"verification_code": code})
                # 可选流程：集成自己发码
                if await self._async_send_code(
                    mobile, did, sign_secret, vrf_key, errors
                ):
                    self._auto_sent = True
                    return await self.async_step_verify_sent()
                # 发送失败：回到本表单
        defaults = dict(self._flat) if self._flat else {"mobile": self._mobile}
        defaults["verification_code"] = ""
        return self.async_show_form(
            step_id="user",
            data_schema=_user_schema(defaults),
            errors=errors,
        )

    async def _async_verify(self, user_input: dict[str, Any] | None) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            code = str(user_input.get("verification_code") or "").strip()
            if not code:
                errors["base"] = "invalid_code"
            else:
                new_data, login_errors = await self._async_login(
                    self._flat, self._mobile, code
                )
                errors.update(login_errors)
                if new_data is not None:
                    scan_interval = self._flat.get(
                        CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
                    )
                    options = {CONF_SCAN_INTERVAL: scan_interval}
                    existing = self._async_current_entries()
                    if existing:
                        self.hass.config_entries.async_update_entry(
                            existing[0],
                            data={**dict(existing[0].data), **new_data},
                            options={**dict(existing[0].options), **options},
                        )
                        await self.hass.config_entries.async_reload(existing[0].entry_id)
                        return self.async_abort(reason="reauth_successful")

                    await self.async_set_unique_id(new_data["vin"])
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title=f"一汽大众 {new_data['vin'][-6:]}",
                        data=new_data,
                        options=options,
                    )

            # 登录失败后回到完整表单，允许修改 Did / 签名密钥 / VIN 等参数。
            defaults = dict(self._flat)
            defaults["verification_code"] = ""
            return self.async_show_form(
                step_id="user",
                data_schema=_user_schema(defaults),
                errors=errors,
            )

        step = "verify_sent" if self._auto_sent else "verify"
        return self.async_show_form(
            step_id=step,
            data_schema=_verify_schema(),
            errors=errors,
            description_placeholders={"mobile": self._mobile},
        )

    async def async_step_verify(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        return await self._async_verify(user_input)

    async def async_step_verify_sent(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        return await self._async_verify(user_input)

    # ------------------------------------------------------------------ 重新认证（refresh_token 过期时由 HA 自动进入）
    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> FlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        entry_data = dict(entry.data or {})
        flat: dict[str, Any] = {}
        if user_input is not None:
            flat = _flatten(user_input)
            mobile = str(flat.get("mobile") or "").strip()
            code = str(flat.get("verification_code") or "").strip()
            # 协议参数全部沿用条目；旧版条目可能缺少签名密钥，用本机旧版默认值迁移。
            client_id = (
                str(entry_data.get(CONF_CLIENT_ID) or DEFAULT_CLIENT_ID).strip()
            )
            sign_secret = (
                str(
                    flat.get(CONF_SIGN_SECRET)
                    or entry_data.get(CONF_SIGN_SECRET)
                    or LEGACY_SIGN_SECRET
                    or ""
                ).strip()
            )
            vrf_key = str(entry_data.get(CONF_VRF_KEY) or "").strip()
            if not mobile:
                errors["base"] = "need_mobile"
            elif not sign_secret:
                errors["base"] = "missing_settings"
            elif not code and not vrf_key:
                errors["base"] = "need_code"
            else:
                did = (
                    str(flat.get(CONF_DID) or "").strip()
                    or str(entry_data.get(CONF_DID) or "").strip()
                    or LEGACY_DID.strip()
                    or _generate_did()
                )
                flat = {
                    **entry_data,
                    "mobile": mobile,
                    "verification_code": code,
                    CONF_CLIENT_ID: client_id,
                    CONF_SIGN_SECRET: sign_secret,
                    CONF_VRF_KEY: vrf_key,
                    CONF_DID: did,
                }
                self._mobile = mobile
                self._flat = flat
                if code:
                    self._auto_sent = False
                    return await self.async_step_reauth_verify(
                        {"verification_code": code}
                    )
                if await self._async_send_code(
                    mobile, did, sign_secret, vrf_key, errors
                ):
                    self._auto_sent = True
                    return await self.async_step_reauth_verify_sent()

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=_reauth_schema(
                entry_data, flat if user_input else None
            ),
            errors=errors,
            description_placeholders={"title": entry.title},
        )

    async def _async_reauth_verify(
        self, user_input: dict[str, Any] | None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        entry_data = dict(entry.data or {})
        mobile = self._mobile or str(entry_data.get("mobile") or "")
        if user_input is not None:
            code = str(user_input.get("verification_code") or "").strip()
            if not code:
                errors["base"] = "invalid_code"
            else:
                new_data, login_errors = await self._async_login(
                    self._flat,
                    mobile,
                    code,
                    fallback_vin=str(entry_data.get("vin") or ""),
                    fallback_did=str(entry_data.get(CONF_DID) or ""),
                )
                errors.update(login_errors)
                if new_data is not None:
                    self.hass.config_entries.async_update_entry(
                        entry,
                        data={**entry_data, **new_data},
                    )
                    await self.hass.config_entries.async_reload(entry.entry_id)
                    return self.async_abort(reason="reauth_successful")

            # 登录失败后回到 reauth_confirm；高级里可修正 Did / 签名密钥。
            defaults = {**self._flat, "verification_code": ""}
            return self.async_show_form(
                step_id="reauth_confirm",
                data_schema=_reauth_schema(entry_data, defaults),
                errors=errors,
                description_placeholders={"title": entry.title},
            )

        step = "reauth_verify_sent" if self._auto_sent else "reauth_verify"
        return self.async_show_form(
            step_id=step,
            data_schema=_reauth_verify_schema(),
            errors=errors,
            description_placeholders={"title": entry.title, "mobile": mobile},
        )

    async def async_step_reauth_verify(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        return await self._async_reauth_verify(user_input)

    async def async_step_reauth_verify_sent(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        return await self._async_reauth_verify(user_input)

    # ------------------------------------------------------------------ 共用：发送验证码
    async def _async_send_code(
        self,
        mobile: str,
        did: str,
        sign_secret: str,
        vrf_key: str,
        errors: dict[str, str],
    ) -> bool:
        session = async_get_clientsession(self.hass)
        try:
            await send_verification_code(
                session, mobile, did=did, secret=sign_secret, vrf_key=vrf_key
            )
        except OneAppError as err:
            _LOGGER.warning("fawvw: send sms code failed: %s", err)
            errors["base"] = "send_code_failed"
            return False
        except ValueError as err:
            _LOGGER.warning("fawvw: invalid vrf key: %s", err)
            errors["base"] = "invalid_vrf_key"
            return False
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.warning("fawvw: send sms code connection failed: %s", err)
            errors["base"] = "cannot_connect"
            return False
        return True

    # ------------------------------------------------------------------ 共用：验证码 → idToken → MBB 换票 → 校验 status
    async def _async_login(
        self,
        flat: dict[str, Any],
        mobile: str,
        code: str,
        *,
        fallback_vin: str = "",
        fallback_did: str = "",
    ) -> tuple[dict[str, Any] | None, dict[str, str]]:
        errors: dict[str, str] = {}
        session = async_get_clientsession(self.hass)
        client_id = str(flat.get(CONF_CLIENT_ID) or DEFAULT_CLIENT_ID).strip()
        sign_secret = str(flat.get(CONF_SIGN_SECRET) or "").strip()
        vrf_key = str(flat.get(CONF_VRF_KEY) or "").strip()
        did = str(flat.get(CONF_DID) or fallback_did or "").strip()
        if not client_id or not sign_secret:
            errors["base"] = "missing_settings"
            return None, errors
        if not did:
            did = _generate_did()
        vin = str(flat.get("vin") or "").strip().upper() or fallback_vin.strip().upper()

        # 1) 验证码登录 → accessToken
        try:
            login_data = await login_by_verification_code(
                session, mobile, code, did=did, secret=sign_secret
            )
        except OneAppError as err:
            key = _login_error_key(err)
            _LOGGER.log(
                _login_log_level(key),
                "fawvw: sms login failed (%s): %s",
                key,
                err,
            )
            errors["base"] = key
            return None, errors
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.error("fawvw: sms login connection failed: %s", err)
            errors["base"] = "cannot_connect"
            return None, errors

        oneapp_access = str(login_data.get("accessToken") or "")
        oneapp_id_token = str(login_data.get("idToken") or "")
        oneapp_refresh = str(
            login_data.get("refreshToken")
            or login_data.get("refresh_token")
            or ""
        )

        # 2) 没带 idToken 就补取
        if not oneapp_id_token and oneapp_access:
            try:
                oneapp_id_token = await get_id_token(
                    session, oneapp_access, did=did, secret=sign_secret
                )
            except OneAppError as err:
                _LOGGER.error("fawvw: get idToken failed: %s", err)
                key = _login_error_key(err)
                errors["base"] = (
                    key
                    if key in ("rate_limited", "signature_failed", "upstream_error")
                    else "id_token_failed"
                )
                return None, errors
            except (aiohttp.ClientError, TimeoutError) as err:
                _LOGGER.error("fawvw: get idToken connection failed: %s", err)
                errors["base"] = "cannot_connect"
                return None, errors

        if not oneapp_id_token:
            _LOGGER.error("fawvw: login returned no idToken")
            errors["base"] = "id_token_failed"
            return None, errors

        # 3) idToken → mbboauth → MBB refresh_token
        try:
            exchanged = await exchange_id_token(session, oneapp_id_token, client_id)
        except FawvwApiError as err:
            _LOGGER.error("fawvw: mbb exchange failed: %s", err)
            errors["base"] = _mbb_error_key(err)
            return None, errors
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.error("fawvw: mbb exchange connection failed: %s", err)
            errors["base"] = "cannot_connect"
            return None, errors

        refresh_token = str(exchanged.get("refresh_token") or "")
        access_token = str(exchanged.get("access_token") or "")
        if not refresh_token:
            _LOGGER.error("fawvw: mbb exchange returned no refresh_token")
            errors["base"] = "mbb_exchange_failed"
            return None, errors

        # 4) 取车辆 / 校验 status
        try:
            if not vin:
                vins = await get_vehicles(session, access_token, DEFAULT_FAL_BASE)
                if not vins:
                    errors["base"] = "no_vehicle"
                    return None, errors
                vin = vins[0]
            await get_status(session, access_token, vin, DEFAULT_MAL_BASE)
        except FawvwApiError as err:
            _LOGGER.warning("fawvw: status check failed: %s", err)
            errors["base"] = _status_error_key(err)
            return None, errors
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.warning("fawvw: status connection failed: %s", err)
            errors["base"] = "cannot_connect"
            return None, errors

        new_data = {
            "refresh_token": refresh_token,
            "vin": vin,
            "mobile": mobile,
            CONF_CLIENT_ID: client_id,
            CONF_SIGN_SECRET: sign_secret,
            CONF_VRF_KEY: vrf_key,
            CONF_DID: did,
            CONF_ONAPP_ACCESS_TOKEN: oneapp_access,
            CONF_ONAPP_REFRESH_TOKEN: oneapp_refresh,
            "mal_base": DEFAULT_MAL_BASE,
            "fal_base": DEFAULT_FAL_BASE,
            "device_name": f"一汽大众 {vin[-6:]}",
        }
        return new_data, errors

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry) -> config_entries.OptionsFlow:
        return FawvwOptionsFlow(config_entry)


class FawvwOptionsFlow(config_entries.OptionsFlow):
    def __init__(self, entry: config_entries.ConfigEntry) -> None:
        self.entry = entry

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        if user_input is not None:
            return self.async_create_entry(
                title="", data={**dict(self.entry.options), **user_input}
            )
        defaults = dict(self.entry.options)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_SCAN_INTERVAL,
                        default=defaults.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
                    ): vol.All(int, vol.Range(min=MIN_SCAN_INTERVAL, max=3600)),
                    vol.Optional(
                        CONF_GEOCODE_PROVIDER,
                        default=defaults.get(
                            CONF_GEOCODE_PROVIDER, DEFAULT_GEOCODE_PROVIDER
                        ),
                    ): vol.In(GEOCODE_PROVIDERS),
                    vol.Optional(
                        CONF_AMAP_KEY, default=defaults.get(CONF_AMAP_KEY, "")
                    ): str,
                }
            ),
        )
