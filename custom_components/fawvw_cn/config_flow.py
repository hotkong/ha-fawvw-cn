"""Config flow：手机号 + 短信验证码，一步接入；支持过期后重新认证（reauth）。

流程：
  1. 在 App 里点一次「获取验证码」（发码需要 App 的 securityCode，集成暂时不自己发）
  2. 在集成里填手机号 + 验证码
  3. POST /account/login/loginByVerificationCode/v1 → accessToken
     → GET /account/token/getIdToken/v1 → idToken
     → mbboauth grant_type=id_token → MBB refresh_token
  4. 取车辆/校验 status → 写 config entry

如果已有条目，重新填写会**就地更新**（不报 already_configured）。
refresh_token 过期时 coordinator 抛 ConfigEntryAuthFailed，HA 会自动进入 reauth 流程（同一个表单）。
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
    CONF_SCAN_INTERVAL,
    CONF_SIGN_SECRET,
    DEFAULT_FAL_BASE,
    DEFAULT_GEOCODE_PROVIDER,
    DEFAULT_MAL_BASE,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    GEOCODE_PROVIDERS,
    MIN_SCAN_INTERVAL,
)
from .oneapp import OneAppError, get_id_token, login_by_verification_code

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


def _user_schema(defaults: dict[str, Any] | None = None) -> vol.Schema:
    """单屏表单：account 必填；advanced 折叠。"""
    values = defaults or {}
    return vol.Schema(
        {
            vol.Required(_SECTION_ACCOUNT): section(
                vol.Schema(
                    {
                        vol.Required("mobile", default=str(values.get("mobile") or "")): str,
                        vol.Required(
                            "verification_code",
                            default=str(values.get("verification_code") or ""),
                        ): str,
                        vol.Required(CONF_CLIENT_ID): str,
                        vol.Required(CONF_SIGN_SECRET): str,
                    }
                )
            ),
            vol.Optional(_SECTION_ADVANCED): section(
                vol.Schema(
                    {
                        vol.Optional(
                            "vin", default=str(values.get("vin") or "")
                        ): str,
                        vol.Optional(CONF_DID): str,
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


def _reauth_schema(entry_data: dict[str, Any]) -> vol.Schema:
    """重新认证表单：手机号 + 验证码 + 登录所需协议参数。"""
    return vol.Schema(
        {
            vol.Required("mobile", default=str(entry_data.get("mobile") or "")): str,
            vol.Required("verification_code"): str,
            vol.Required(
                CONF_CLIENT_ID, default=str(entry_data.get(CONF_CLIENT_ID) or "")
            ): str,
            vol.Required(CONF_SIGN_SECRET): str,
            vol.Optional(
                CONF_DID, default=str(entry_data.get(CONF_DID) or "")
            ): str,
        }
    )


class FawvwConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            flat = _flatten(user_input)
            mobile = str(flat.get("mobile") or "").strip()
            code = str(flat.get("verification_code") or "").strip()
            if not mobile:
                errors["base"] = "need_mobile"
            elif not code:
                errors["base"] = "invalid_code"
            else:
                new_data, login_errors = await self._async_login(flat, mobile, code)
                errors.update(login_errors)
                if new_data is not None:
                    scan_interval = flat.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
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

        return self.async_show_form(
            step_id="user", data_schema=_user_schema(), errors=errors
        )

    # ------------------------------------------------------------------
    # 重新认证（refresh_token 过期时由 HA 自动进入）
    # ------------------------------------------------------------------
    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> FlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        entry_data = dict(entry.data or {})
        if user_input is not None:
            mobile = str(user_input.get("mobile") or "").strip()
            code = str(user_input.get("verification_code") or "").strip()
            if not mobile:
                errors["base"] = "need_mobile"
            elif not code:
                errors["base"] = "invalid_code"
            else:
                new_data, login_errors = await self._async_login(
                    user_input,
                    mobile,
                    code,
                    fallback_vin=str(entry_data.get("vin") or ""),
                    fallback_did=str(entry_data.get(CONF_DID) or ""),
                )
                errors.update(login_errors)
                if new_data is not None:
                    self.hass.config_entries.async_update_entry(
                        entry, data={**entry_data, **new_data}
                    )
                    await self.hass.config_entries.async_reload(entry.entry_id)
                    return self.async_abort(reason="reauth_successful")

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=_reauth_schema(entry_data),
            errors=errors,
            description_placeholders={"title": entry.title},
        )

    # ------------------------------------------------------------------
    # 共用：验证码 → idToken → MBB 换票 → 校验 status
    # ------------------------------------------------------------------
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
        client_id = str(flat.get(CONF_CLIENT_ID) or "").strip()
        sign_secret = str(flat.get(CONF_SIGN_SECRET) or "").strip()
        did = str(flat.get(CONF_DID) or fallback_did or "").strip()
        if not client_id or not sign_secret:
            errors["base"] = "missing_settings"
            return None, errors
        if not did:
            did = f"VW_APP_HA_{uuid.uuid4().hex[:16]}_Android12_4.29.0"
        vin = str(flat.get("vin") or "").strip().upper() or fallback_vin.strip().upper()

        # 1) 验证码登录 → accessToken
        try:
            login_data = await login_by_verification_code(
                session, mobile, code, did=did, secret=sign_secret
            )
        except OneAppError as err:
            _LOGGER.warning("fawvw: sms login failed: %s", err)
            errors["base"] = "invalid_code"
            return None, errors
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.warning("fawvw: sms login connection failed: %s", err)
            errors["base"] = "cannot_connect"
            return None, errors

        oneapp_access = str(login_data.get("accessToken") or "")
        oneapp_id_token = str(login_data.get("idToken") or "")

        # 2) 没带 idToken 就补取
        if not oneapp_id_token and oneapp_access:
            try:
                oneapp_id_token = await get_id_token(
                    session, oneapp_access, did=did, secret=sign_secret
                )
            except OneAppError as err:
                _LOGGER.warning("fawvw: get idToken failed: %s", err)
                errors["base"] = "invalid_auth"
                return None, errors
            except (aiohttp.ClientError, TimeoutError) as err:
                _LOGGER.warning("fawvw: get idToken connection failed: %s", err)
                errors["base"] = "cannot_connect"
                return None, errors

        if not oneapp_id_token:
            errors["base"] = "invalid_auth"
            return None, errors

        # 3) idToken → mbboauth → MBB refresh_token
        try:
            exchanged = await exchange_id_token(session, oneapp_id_token, client_id)
        except FawvwApiError as err:
            _LOGGER.warning("fawvw: mbb exchange failed: %s", err)
            errors["base"] = "invalid_auth"
            return None, errors
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.warning("fawvw: mbb exchange connection failed: %s", err)
            errors["base"] = "cannot_connect"
            return None, errors

        refresh_token = str(exchanged.get("refresh_token") or "")
        access_token = str(exchanged.get("access_token") or "")
        if not refresh_token:
            errors["base"] = "invalid_auth"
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
            errors["base"] = "cannot_connect"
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
            CONF_DID: did,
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
