"""一汽大众 App 的请求签名（oneapp-api.faw-vw.com）。

2026-12-15 从内存 dex 反汇编并实测验证（详见集成文档 02-接口与签名.md §4）：

    aligned = timestamp_ms - timestamp_ms % 600000        # 10 分钟桶
    key     = PBKDF2-HMAC-SHA256(secret, str(aligned), 100000, 32)
    msg     = str(timestamp_ms) + nonce + encoded_query + body_bytes
    sign    = Base64(HMAC-SM3(key, msg))

SM3 用纯 Python 实现，避免依赖 OpenSSL 是否编译了国密算法。
"""

from __future__ import annotations

import base64
import hashlib

BUCKET_MS = 600_000
PBKDF2_ITERATIONS = 100_000
PBKDF2_KEYLEN = 32

_IV = (
    0x7380166F, 0x4914B2B9, 0x172442D7, 0xDA8A0600,
    0xA96F30BC, 0x163138AA, 0xE38DEE4D, 0xB0FB0E4E,
)
_MASK = 0xFFFFFFFF


def _rotl(x: int, n: int) -> int:
    n %= 32
    return ((x << n) | (x >> (32 - n))) & _MASK


def _p0(x: int) -> int:
    return x ^ _rotl(x, 9) ^ _rotl(x, 17)


def _p1(x: int) -> int:
    return x ^ _rotl(x, 15) ^ _rotl(x, 23)


def sm3(data: bytes) -> bytes:
    """SM3 摘要（GB/T 32905）。"""
    msg = bytearray(data)
    bit_len = len(data) * 8
    msg.append(0x80)
    while len(msg) % 64 != 56:
        msg.append(0)
    msg += bit_len.to_bytes(8, "big")

    v = list(_IV)
    for i in range(0, len(msg), 64):
        block = msg[i:i + 64]
        w = [int.from_bytes(block[j * 4:j * 4 + 4], "big") for j in range(16)]
        for j in range(16, 68):
            x = w[j - 16] ^ w[j - 9] ^ _rotl(w[j - 3], 15)
            w.append(_p1(x) ^ _rotl(w[j - 13], 7) ^ w[j - 6])
        w1 = [w[j] ^ w[j + 4] for j in range(64)]

        a, b, c, d, e, f, g, h = v
        for j in range(64):
            t = 0x79CC4519 if j < 16 else 0x7A879D8A
            a12 = _rotl(a, 12)
            ss1 = _rotl((a12 + e + _rotl(t, j)) & _MASK, 7)
            ss2 = ss1 ^ a12
            ff = (a ^ b ^ c) if j < 16 else ((a & b) | (a & c) | (b & c))
            gg = (e ^ f ^ g) if j < 16 else ((e & f) | ((~e) & g))
            tt1 = (ff + d + ss2 + w1[j]) & _MASK
            tt2 = (gg + h + ss1 + w[j]) & _MASK
            d = c
            c = _rotl(b, 9)
            b = a
            a = tt1
            h = g
            g = _rotl(f, 19)
            f = e
            e = _p0(tt2)
        v = [v[0] ^ a, v[1] ^ b, v[2] ^ c, v[3] ^ d,
             v[4] ^ e, v[5] ^ f, v[6] ^ g, v[7] ^ h]

    return b"".join(x.to_bytes(4, "big") for x in v)


def hmac_sm3(key: bytes, msg: bytes) -> bytes:
    """HMAC-SM3（块长 64 字节，输出 32 字节）。"""
    if len(key) > 64:
        key = sm3(key)
    key = key + b"\x00" * (64 - len(key))
    o_key_pad = bytes(b ^ 0x5C for b in key)
    i_key_pad = bytes(b ^ 0x36 for b in key)
    return sm3(o_key_pad + sm3(i_key_pad + msg))


def sign_query(
    timestamp_ms: int,
    nonce: str,
    query: str,
    body: bytes = b"",
    *,
    secret: str,
) -> str:
    """算 x-fawvw-sign。

    query 是 URL `?` 之后的完整 query（含 timestamp/nonce，顺序与发出的一致）。
    secret 由用户在集成配置里填写（本仓库不内置任何厂商密钥）。
    """
    if not secret:
        raise ValueError("sign secret is not configured")
    aligned = timestamp_ms - (timestamp_ms % BUCKET_MS)
    key = hashlib.pbkdf2_hmac(
        "sha256", secret.encode(), str(aligned).encode(),
        PBKDF2_ITERATIONS, dklen=PBKDF2_KEYLEN,
    )
    msg = str(timestamp_ms).encode() + nonce.encode() + query.encode() + body
    return base64.b64encode(hmac_sm3(key, msg)).decode()
