"""oneapp-api.faw-vw.com 的登录接口（带 x-fawvw-sign 签名）。

2026-12-15 实测通过：
  POST /account/login/loginByVerificationCode/v1  {mobile, verificationCode}
  GET  /account/token/getIdToken/v1?did=<Did>      （带 Authorization: Bearer <accessToken>）

流程：验证码登录 → accessToken → getIdToken → mbboauth 换 MBB refresh_token。
"""

from __future__ import annotations

import json
import time
import urllib.parse
import uuid
from typing import Any

import aiohttp

from .const import ONAPP_BASE
from .sign import sign_query
from .vrf import generate_security_code


class OneAppError(Exception):
    """oneapp-api 请求/业务错误。"""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def _response_access_token(value: str | None) -> str:
    """从响应头 Authorization 提取新 accessToken（可能带 Bearer 前缀）。"""
    token = str(value or "").strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    return token


def _headers(
    did: str, sig: str, token: str = "", *, bearer: bool = True
) -> dict[str, str]:
    headers = {
        "Accept-Language": "zh_CN_#Hans",
        "x-fawvw-sign": sig,
        "x-microservice-name": "api-gateway",
        "x-namespace-code": "production",
        "Did": did,
        "rh-version": "4.29.0",
        "entry": "vwapp",
        "platform": "android",
        "accept": "application/json",
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": "okhttp/4.12.0",
    }
    if token:
        # oneapp 业务接口（如 get-gps-list）要求裸 accessToken；
        # 登录/换 idToken 接口则用 Bearer。两者不要混用。
        headers["Authorization"] = ("Bearer " + token) if bearer else token
    return headers


async def _request(
    session: aiohttp.ClientSession,
    method: str,
    path: str,
    *,
    params: str = "",
    payload: dict[str, Any] | None = None,
    token: str = "",
    did: str,
    secret: str,
    bearer: bool = True,
    token_out: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ts = int(time.time() * 1000)
    nonce = uuid.uuid4().hex
    query = (params + "&" if params else "") + f"timestamp={ts}&nonce={nonce}"
    body = (
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if payload is not None
        else b""
    )
    sig = sign_query(ts, nonce, query, body, secret=secret)
    kwargs: dict[str, Any] = {
        "headers": _headers(did, sig, token, bearer=bearer),
        "timeout": aiohttp.ClientTimeout(total=25),
    }
    if payload is not None:
        kwargs["data"] = body
    url = f"{ONAPP_BASE}{path}?{query}"
    async with session.request(method, url, **kwargs) as resp:
        # App 的 SignAuthInterceptor 会在响应头 Authorization 下发新 token；
        # 任何状态码都要先接住，避免刚下发的新 token 随着异常被丢掉。
        new_token = _response_access_token(resp.headers.get("Authorization"))
        if new_token and token_out is not None:
            token_out["access_token"] = new_token
        raw = await resp.read()
        text = raw.decode("utf-8", "replace")
        if resp.status != 200:
            raise OneAppError(f"{path} HTTP {resp.status}: {text[:300]}", resp.status)
        try:
            data = json.loads(text)
        except ValueError as err:
            raise OneAppError(f"{path}: bad json: {text[:200]}", resp.status) from err
        if str(data.get("returnStatus", "")).upper() != "SUCCEED":
            msg = data.get("errorMessage") or data.get("errorCode") or text[:200]
            raise OneAppError(f"{path}: {msg}", resp.status)
        return data.get("data") or {}


async def login_by_verification_code(
    session: aiohttp.ClientSession,
    mobile: str,
    verification_code: str,
    *,
    did: str,
    secret: str,
) -> dict[str, Any]:
    """验证码登录，返回 LoginResponseData（accessToken / idToken / refreshToken / userInfo…）。"""
    return await _request(
        session,
        "POST",
        "/account/login/loginByVerificationCode/v1",
        payload={"mobile": mobile, "verificationCode": verification_code},
        did=did,
        secret=secret,
    )


async def get_id_token(
    session: aiohttp.ClientSession,
    access_token: str,
    *,
    did: str,
    secret: str,
) -> str:
    """拿 accessToken 换 idToken（给 mbboauth 用）。"""
    data = await _request(
        session,
        "GET",
        "/account/token/getIdToken/v1",
        params="did=" + urllib.parse.quote(did),
        token=access_token,
        did=did,
        secret=secret,
    )
    return str(data.get("idToken") or "")


async def get_vehicle_gps_list(
    session: aiohttp.ClientSession,
    access_token: str,
    vin: str,
    *,
    did: str,
    secret: str,
    token_out: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """实时车辆位置（App 的「爱车」页在车辆行驶时使用这个接口）。

    GET /mycar/car-networking/carfinder/v1/get-gps-list?vin=<VIN>&timestamp=...&nonce=...
    Authorization 的格式会随 token 来源变化：App 的 token 曾用裸 accessToken，
    集成登录拿到的 token 需要 Bearer；这里两种都试一次。
    """
    params = "vin=" + urllib.parse.quote(vin, safe="")
    last_err: OneAppError | None = None
    # 从集成登录流程拿到的 token 目前需要 Bearer；App 旧 token 是裸值。
    # 两种都试一次，避免把某个来源的格式写死。
    for bearer in (True, False):
        try:
            return await _request(
                session,
                "GET",
                "/mycar/car-networking/carfinder/v1/get-gps-list",
                params=params,
                token=access_token,
                did=did,
                secret=secret,
                bearer=bearer,
                token_out=token_out,
            )
        except OneAppError as err:
            last_err = err
            if (
                err.status not in (401, 403)
                and "ACCOUNT.TOKEN" not in str(err)
                and "AT非法" not in str(err)
            ):
                raise
    if last_err is not None:
        raise last_err
    raise OneAppError("/mycar/car-networking/carfinder/v1/get-gps-list: no auth mode")


async def refresh_oneapp_access_token(
    session: aiohttp.ClientSession,
    refresh_token: str,
    *,
    did: str,
    secret: str,
) -> dict[str, Any]:
    """用 refreshToken 续 oneapp accessToken。

    登录响应若没有 refreshToken，这个函数不会被调用。
    """
    return await _request(
        session,
        "POST",
        "/account/token/refreshToken/v1",
        payload={"refreshToken": refresh_token},
        did=did,
        secret=secret,
    )


async def send_verification_code(
    session: aiohttp.ClientSession,
    mobile: str,
    *,
    did: str,
    secret: str,
    vrf_key: str,
) -> dict[str, Any]:
    """匿名发送短信验证码（securityCode 由本地 VRF 生成，见 vrf.py）。"""
    return await _request(
        session,
        "POST",
        "/account/code/sendVerificationCodeByAnonymous/v1",
        payload={
            "mobile": mobile,
            "securityCode": generate_security_code(did, vrf_key),
            "type": "LOGIN_OR_REGISTER_BY_VERIFICATION_CODE",
        },
        did=did,
        secret=secret,
    )
