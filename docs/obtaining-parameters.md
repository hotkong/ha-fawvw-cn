# 如何获取协议参数（脱敏版）

> 本文只说明**从哪里获得**这三个参数以及如何验证，**不包含任何实际密钥、Client ID、设备标识、手机号或 VIN**。
> 拿到的值只填进你自己的 Home Assistant，不要提交到本仓库、Issue、讨论区、群聊或任何公开位置。
> 本项目与一汽大众官方无关；请只操作自己的车辆和账号，并自行评估、遵守 App 的许可与厂商条款。

## 0. 适用版本与前提

- 本项目按 **一汽大众官方 App 4.29.0（Android）** 的接口与参数适配；App 升级后，Client ID、Did 格式、签名密钥和接口都可能变化。
- App 的 APK 带有加固壳，业务代码静态分析收益低；登录/车况链路还可能做证书固定，普通手机代理抓包通常看不到明文业务请求。
- 获取这些值需要能读取**你自己 App 的私有数据 / native 库**的调试环境（root 设备、可调试的自己的安装，或从自己设备提取 APK 后分析）。App 可能检测 Magisk / LSPosed / Frida 等环境并退出——先确保 App 能在你的调试方式下正常运行，再尝试提取。
- 本项目不再提供自动提取工具；以下是从 4.29.0 实测过的路线整理出的复现步骤，**不同版本/设备的偏移和检测策略可能不同**。

## 1. 三个参数

| 表单字段 | 必填 | 含义 | 提取难度 |
|---|---|---|---|
| Client ID | 是 | mbboauth 的 `X-Client-Id`；App 全局固定值，所有用户相同 | 低：请求头或 App 数据里可看到 |
| App Did | 否 | App 的设备标识请求头，形如 `VW_APP_<型号>_<设备串>_Android12_4.29.0` | 中：请求头 / 内存里可看到；也可先留空让集成生成 |
| App signing secret | 是 | oneapp-api 的 `x-fawvw-sign` 签名密钥（PBKDF2-HMAC-SHA256 + HMAC-SM3） | 高：需分析 native 库，网络流量里没有 |

## 2. Client ID

它在 App 换 MBB token 的请求里作为请求头 `X-Client-Id` 出现（mbboauth 主机），也是 App 内置的全局值，不是你的账号密码。

获取路线：

1. **看请求头**：用能抓到 App 明文请求的调试手段，找到登录后换取 MBB token 的请求，记下请求头 `X-Client-Id`。
2. **看 App 私有数据**：在有 root/调试能力的环境里，查看 App 的 `shared_prefs/Faw-SharedPreference.xml`（或内存字符串），搜索 `CARNETLIB_CLIENTID` 相关键；它的值就是 Client ID。

> 不同 App 版本的键名可能不同。该值是 App 全局的，但本仓库仍不内置；请填进自己的 HA 配置条目。

## 3. App Did

Did 是 App 发给 oneapp-api 的设备标识请求头，典型格式：

```
VW_APP_<机型>_<设备串>_Android12_4.29.0
```

它出现在：

- oneapp-api 请求头 `Did`；
- `GET /account/token/getIdToken/v1?did=<Did>` 的 query 参数；
- App 发短信验证码时生成 `securityCode`（VRF）所用的设备上下文。

获取路线：

1. 抓你 App 的发码/登录请求，直接看 `Did` 头；
2. 或在 App 内存/日志里搜索以 `VW_APP_` 开头的字符串。

**集成里可以先留空**：留空时集成会自动生成 `VW_APP_HA_<16hex>_Android12_4.29.0` 并保存。如果短信登录失败，再把这里改成「发验证码那台 App」的 Did，建议两边保持一致。

> Did 含设备指纹，属于个人标识，不要发到公开仓库、Issue 或群聊。

## 4. App signing secret

这个值**不在网络流量里**，需要从 App 的原生库提取。4.29.0 的主要位置：

- APK 中的 `lib/arm64-v8a/libnative-lib.so`；
- native 库里有 `getSignAuthSecretKey`（以及 `getSafeKey` / `getSafeVrfKey`）相关的 JNI 函数。

复现思路（4.29.0 实测）：

1. 从自己的设备或自己下载的 APK 取出 `libnative-lib.so`；
2. 用 Ghidra、radare2、objdump 等工具找 `getSignAuthSecretKey` 入口，继续看它转发到的公共函数；
3. 公共函数会先校验包名 / 签名证书，通过后在 `.rodata` 中取出一段密文，用一段 16 字节循环 XOR 的 key 解密；
4. 对 4.29.0，`getSignAuthSecretKey` 解密出的短 ASCII 串就是 `App signing secret`；`getSafeKey` / `getSafeVrfKey` 解密出的是 Base64 的 RSA 私钥（PKCS#8），供 VRF / 发码使用，**不是**这里的 signing secret——这段 Base64 字符串就是集成表单里的 **VRF private key**（可选参数：留空则照旧在 App 里点「获取验证码」；填了且验证码留空则集成自己发码）。

具体密文位置、XOR key 的字节和函数偏移请自行在目标版本里定位；本项目不公开这些值，也不保证不同版本偏移一致。

> 如果选择从运行中的 App 进程内存 dump，注意 App 在部分 root 环境或 Frida / LSPosed / Magisk 下会直接退出；先确保 App 能正常启动并登录。本项目调试时用的是临时内存级 root，再读取 `/proc/<pid>/mem`，不是把这些值写在运行环境里。

### 验证提取到的 secret

用提取到的 secret 按以下算法生成 `x-fawvw-sign`，去调一个只读接口即可验证：

```
aligned = timestamp_ms - timestamp_ms % 600000        # 10 分钟桶
key     = PBKDF2-HMAC-SHA256(secret, str(aligned), 100000, 32)
msg     = str(timestamp_ms) + nonce + encodedQuery + bodyBytes
sign    = Base64_NO_WRAP(HMAC-SM3(key, msg))
```

- `timestamp`：13 位毫秒；`nonce`：32 位 hex，每次唯一；
- `encodedQuery`：URL `?` 之后的完整 query（含 `timestamp`、`nonce`）；
- `bodyBytes`：POST body 的 UTF-8 字节，GET 为空；
- 请求头放 `x-fawvw-sign`，并按要求带 `Did` 等 App 头。

可以调 `GET https://oneapp-api.faw-vw.com/support/appSetting/getAppSetting/v1?timestamp=<ts>&nonce=<nonce>` 验证：签名正确时返回 `200`、`returnStatus: SUCCEED`。本项目不随公开仓库附带任何真实密钥。

## 5. 填写后仍登录失败？

按顺序检查：

1. **Client ID / signing secret 是否填反或复制错**；表单会直接提示 `missing_settings`。
2. **Did 是否可用**：留空会自动生成 `VW_APP_HA_<16hex>_Android12_4.29.0`（已验证可发码、可登录）；如果失败，再填自己 App 的 Did 重试。
3. **验证码是否已过期**：默认在官方 App 里点「获取验证码」后把码填进表单；若填了 VRF 私钥且验证码留空，集成会在提交时自己发送。两种情况验证码放久了都会过期，重新发一次即可。
4. **scope / 接口版本**：本项目固定使用 `t2_fawvw:fal`，`/api` 走 mal-*，`/fs-car` 走 fal-*；App 大版本升级后可能需要重新适配。
5. **App 是否在别处登录**：同账号在手机 App 重新登录可能把 HA 的 refresh_token 顶掉，回到 HA 重新认证即可。

## 6. 参考项目与来源

- [`hytaoist/faw-vw-auto`](https://github.com/hytaoist/faw-vw-auto)：已归档的旧项目，登录接口与当前版本不同，只能作为历史参考，**不能用它直接拿到这里的三个参数**；
- [`its-me-prash/vwgroup-connect-ha`](https://github.com/its-me-prash/vwgroup-connect-ha)：欧盟 VAG 云栈实现，架构可参考，但中国区使用不同的主权栈，**不能直接复用**；
- 本项目遵守工作区的公开内容规范：**公开仓库不内置厂商密钥和设备标识**；如果需要参数，按上面路线从自己的 App 提取。

## 7. 免责声明

复刻 App 云接口可能违反厂商用户协议；本文仅用于个人学习与自用，不提供任何账号凭据或绕过安全机制的成品。请勿用于商业用途或公开分发提取到的值。使用风险自负。
