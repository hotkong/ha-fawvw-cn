"""一汽大众 App 的 VRF securityCode 生成。

算法（逆向 libnative-lib.so + 运行时样本验证，详见 docs/obtaining-parameters.md）：

    securityCode = Base64( protobuf VRFCode { did(1), timestamp(2), sign(3), version(4) } )
      sign    = Base64( RSA-PKCS1v15-SHA256( private_key, "did|timestamp" ) )
      version = "2"，timestamp = 毫秒时间戳字符串

private_key 是 App 的 VRF RSA-2048 私钥（PKCS#8，base64）——**由用户自行从 App 提取并填进配置**，
本仓库不内置任何厂商密钥。
"""

from __future__ import annotations

import base64
import time

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

_KEY_CACHE: dict[str, object] = {}


def _private_key(key_b64: str):
    key = _KEY_CACHE.get(key_b64)
    if key is None:
        key = serialization.load_der_private_key(
            base64.b64decode(key_b64.strip()), password=None
        )
        _KEY_CACHE[key_b64] = key
    return key


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _pb_str(field: int, s: str) -> bytes:
    b = s.encode("utf-8")
    return bytes([(field << 3) | 2]) + _varint(len(b)) + b


def generate_security_code(
    did: str, key_b64: str, timestamp_ms: int | None = None
) -> str:
    """用 App 的 VRF 私钥生成发短信验证码用的 securityCode。"""
    ts = str(int(time.time() * 1000) if timestamp_ms is None else timestamp_ms)
    sig = _private_key(key_b64).sign(
        f"{did}|{ts}".encode("utf-8"), padding.PKCS1v15(), hashes.SHA256()
    )
    code = (
        _pb_str(1, did)
        + _pb_str(2, ts)
        + _pb_str(3, base64.b64encode(sig).decode())
        + _pb_str(4, "2")
    )
    return base64.b64encode(code).decode()
