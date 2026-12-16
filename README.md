# 一汽大众车况（fawvw_cn）

> Home Assistant 自定义集成：把一汽大众（FAW-Volkswagen）车辆的云端车况接入 HA。
> **状态：v0.2.0（2026-12-17）**，已在 Home Assistant 上以「手机号 + 短信验证码」方式登录并稳定轮询；短信验证码默认在官方 App 里点「获取验证码」（**可选增强**：填 VRF 私钥后可由集成自己发送）。
> **仓库**：[hotkong/ha-fawvw-cn](https://github.com/hotkong/ha-fawvw-cn) ｜ **安装**：HACS 自定义仓库
> 只读集成：读取车况与定位，不含远程控制。

## 功能

| 类别 | 内容 |
|---|---|
| 传感器（15；`原始状态` 默认禁用） | 总里程、剩余油量、续航、综合续航、车外温度、机油液位、机油量、车速；机油保养剩余里程/天数、检查剩余里程/天数；`数据更新`、`位置·地址`、`原始状态`（诊断） |
| 定位（1） | `device_tracker`（GPS，GCJ-02 已转为 WGS-84；属性含原始 GCJ-02 坐标与逆地理编码地址） |
| 按钮（1） | 「刷新车况」：立刻拉一次 status / position，不等下一个轮询周期 |
| 诊断 | 设置 → 设备与服务 → 一汽大众 → 下载诊断信息（token、VIN、手机号只输出 set/missing） |
| 重新认证 | `refresh_token` 过期/失效时自动弹出 reauth 表单，手机号会预填（若条目里已有） |

> 共 **17 个已注册实体**，其中 `原始状态` 默认禁用，因此首次添加后启用 16 个。

> `数据更新` 表示**云端收到主车况快照的时间**（取非 `warning.*` 字段的 `tsTssReceivedUtc` 最大值；缺接收时间时退回 `tsCarSentUtc`），**不是 HA 轮询时间**；停车时它保持不变，车辆上报新数据后才前进。
>
> 位置接口偶尔返回 `204`（本轮没有位置内容）时，集成会保留最后一次有效坐标（重启后也会从 HA 存储恢复），并在 `device_tracker` / `位置·地址` 的 `position_stale` 属性标 `true`；不会直接把 tracker 变成 `unknown`。

## 安装

HACS → 自定义仓库 → 添加 `https://github.com/hotkong/ha-fawvw-cn` → 安装「一汽大众车况」；重启 Home Assistant 后，在「设置 → 设备与服务 → 添加集成」搜索「一汽大众车况」。

手动安装：把 `custom_components/fawvw_cn/` 复制到 HA 的 `/config/custom_components/` 并重启。依赖：无（仅用 HA 自带的 aiohttp / voluptuous 等）。

## 协议参数（需自行填写）

本仓库**不内置任何厂商密钥或设备标识**。添加/重新认证时需要在表单里填写以下参数（只保存在你自己的 HA 配置条目里）：

| 字段 | 必填 | 含义 |
|---|---|---|
| Client ID | 是 | mbboauth 请求头 `X-Client-Id`；App 4.29.0 的全局固定值 |
| App signing secret | 是 | oneapp-api 的 `x-fawvw-sign` 签名密钥（PBKDF2-HMAC-SHA256 + HMAC-SM3 用） |
| VRF private key | 否 | 可选增强：App 发短信时生成 `securityCode` 的 RSA 私钥（PKCS#8 base64）。填了它且表单里验证码留空 → 集成自己发短信；不填则照旧在 App 里点「获取验证码」。本仓库不内置 |
| App Did | 否 | 形如 `VW_APP_<型号>_<设备串>_Android12_4.29.0`；留空会按安装自动生成。若短信登录失败，填「发验证码那台 App」的 Did |

这些值需要从对应版本的官方 App 中提取（本项目按 App 4.29.0 适配）；App 升级后可能需要重新获取。请勿把它们提交到公开仓库、群聊或 Issue。

### 协议参数去哪里取（只指路，不含密钥值）

详细提取过程、验证方法和排错见 [`docs/obtaining-parameters.md`](./docs/obtaining-parameters.md)。

- **Client ID**：抓一次自己 App 的登录/换票请求，看请求头 `X-Client-Id`（mbboauth）；也可以在 App 的私有数据/内存里找 `CARNETLIB_CLIENTID` 相关键。它是 App 全局固定值，不是账号凭据。
- **App Did**：同一批请求的 `Did` 头，形如 `VW_APP_<型号>_<设备串>_Android12_4.29.0`；也可以先留空让集成生成，短信登录失败时再填「发验证码那台 App」的 Did。
- **App signing secret**：不在网络流量里，需要分析 App 4.29.0 的 `libnative-lib.so`，从 `getSignAuthSecretKey` 的解密逻辑提取；本项目不提供现成的自动提取工具。
- **VRF private key（可选）**：同一 native 库里 `getSafeKey` / `getSafeVrfKey` 解密出的一段 Base64（PKCS#8 RSA 私钥，2048 位）；提交发码时用它生成 `securityCode`。不填也能用：照旧在官方 App 里点「获取验证码」即可。
- **背景参考**：`hytaoist/faw-vw-auto`（已归档，旧登录接口）、`its-me-prash/vwgroup-connect-ha`（欧盟 VAG，仅架构参考，中国区不适用）。
- App 有加固与证书固定，普通代理抓包通常看不到明文业务请求；提取需要能读取自己 App 私有数据 / native 库的调试环境。请只操作自己的账号和车辆。

## 登录与续期

- 登录方式只有一种：**手机号 + 短信验证码** + 上面的协议参数。取验证码有两种方式：
  - **默认（App 取码）**：在官方 App 里点「获取验证码」，把收到的验证码填进表单（和以前完全一样，单屏一步登录）；
  - **可选（集成发码）**：在「高级」里填 VRF 私钥、验证码留空 → 提交后集成自己发短信，下一步填验证码。
- 登录和之后的小时级 token 续期由集成完成。
- 登录后拿到 `idToken`，再换 MBB `access_token`（1 小时）+ `refresh_token`（约 5.5 个月）。
- `refresh_token` 过期/失效（HTTP 400/401/403）→ HA 自动进入重新认证；成功后更新原条目并 reload，不需要删除集成。
- 已有条目时再次提交添加表单会**就地更新**，不会产生重复实体。
- 若在手机 App 里用同一账号重新登录，可能把 `refresh_token` 顶成 `invalid_grant`；此时在 HA 里重新认证一次即可。

## 选项

| 选项 | 说明 |
|---|---|
| 轮询间隔 | 默认 **300 秒**（60–3600 秒）；车辆会休眠，不建议过短 |
| 车辆 VIN | 添加时可选；留空自动取账号下第一辆车 |
| 逆地理编码 | `auto` / `amap` / `osm` / `none`；`auto` = 有高德 Key 用高德，否则 OSM |
| 高德 Web 服务 Key | 选 `amap` 或 `auto` 且想用高德时填写（不是 JS API Key） |

- 位置接口返回 GCJ-02，集成转成 WGS-84 后交给 HA 地图；原始坐标保留在 `device_tracker` 的 `gcj02` 属性里。
- 地址只按坐标变化时解析并缓存；失败后 1 小时再重试，不阻塞车况更新。
- 所有 HTTPS 请求都校验证书，不提供关闭校验的开关。

## 已知限制

- **只读**：没有门锁、空调等控制。
- **单辆车**：当前配置条目只跟踪一个 VIN（多车尚未实现）。
- **门窗/车锁 binary_sensor 尚未实现**：原始状态里有 `door_closed` / `door_locked` / `window_closed` 等字段，枚举值尚未逐个确认。
- 燃油车字段已实测；纯电/混动字段与能力集可能不同。
- 部分车况字段在车辆休眠时不更新（接口返回上次采样值）。
- 逆地理编码依赖 OSM/高德；OSM 在国内的地址精度一般。

## 隐私与免责

- 集成不内置账号、密码、VIN、手机号、token、厂商密钥或设备 Did；这些只保存在你自己的 HA 配置条目里。
- 诊断导出已脱敏，不输出 token / VIN / 手机号。
- 协议参数、接口与签名算法随 App 版本可能变化；升级 App 后可能需要更新适配。
- 复刻 App 云接口可能违反厂商用户协议，仅供个人学习与自用；请勿用于商业用途，也请勿公开分发任何账号凭据。使用风险自负。

## 许可

MIT，见 [LICENSE](./LICENSE)。
