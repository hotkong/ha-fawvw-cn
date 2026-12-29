# 一汽大众车况（fawvw_cn）

> Home Assistant 自定义集成：把一汽大众（FAW-Volkswagen）车辆的云端车况接入 HA。
> **状态：v0.3.3（2026-12-22 发布）**
> 已在 Home Assistant 上以「手机号 + 短信验证码」方式登录并轮询；短信验证码默认在官方 App 里点「获取验证码」，也可选择填 VRF 私钥由集成自己发送。
> **仓库**：[hotkong/ha-fawvw-cn](https://github.com/hotkong/ha-fawvw-cn) ｜ **安装**：HACS 自定义仓库
> 只读集成：读取车况、健康报告、定位、行驶状态与车身开闭/门窗明细，不含远程控制。
<img width="378" height="697" alt="image" src="https://github.com/user-attachments/assets/a6b37348-61cb-4165-bb12-f57da872bc5e" />
<img width="404" height="624" alt="image" src="https://github.com/user-attachments/assets/d9e9863f-c81f-419d-ba52-3639fbae1491" />

## 功能

| 类别 | 内容 |
|---|---|
| 车况传感器（16；`原始状态` 默认禁用） | 总里程、剩余油量、续航、综合续航、车外温度、机油液位、机油量、车速、行驶状态（oneapp `drivingStatus`，`RUNNING`/`STOPPED`）；机油保养剩余里程/天数、检查剩余里程/天数；`车况·云端接收时间`、`位置·地址`、`原始状态`（诊断） |
| 健康报告（10） | 动力/刹车/轮胎/车灯/辅助/舒适 6 个系统状态、健康评分、健康状态、告警数（诊断）、`健康·车辆上报时间`（诊断） |
| 车身开闭（14 个 binary_sensor + 1 个汇总传感器） | 汇总：车门、前舱、后备箱、车灯、车窗、天窗；`is_on=True` 表示未正常关闭；`车身·状态` 为汇总传感器。明细：四扇车门、四扇侧车窗 |
| 定位（1） | `device_tracker`：优先 oneapp `get-gps-list` 实时位置，失败时回退 `/cf` 停车位置；GCJ-02 已转为 WGS-84；属性含原始 GCJ-02 坐标、`position_source` 与逆地理编码地址 |
| 按钮（2） | 「刷新车况」：立刻拉一次 status / position，不等下一个轮询周期；「请求车辆上报」：POST VSR statusreport 并轮询 jobstatus，60 秒冷却，后台上报状态写入属性 |
| 服务 | `fawvw_cn.request_status`：手动请求车辆重新上报一次状态（VSR statusreport，轮询 jobstatus 后刷新）；可能唤醒车辆，默认不参与轮询 |
| 诊断 | 设置 → 设备与服务 → 一汽大众 → 下载诊断信息（token、签名密钥、VIN、手机号只输出 set/missing） |
| 重新认证 | `refresh_token` 过期/失效时自动弹出 reauth 表单，只需手机号 + 验证码；签名密钥、Did、VIN、轮询间隔沿用已有条目。登录失败会回到完整表单，可在「高级」里修正 Did 和签名密钥，不会卡在验证码页 |

> 共 **44 个已注册实体**（27 sensor + 14 binary_sensor + tracker + 2 button），其中 `原始状态` 默认禁用，因此首次添加后默认启用 43 个。
>
> `车况·云端接收时间` 表示**云端收到主车况快照的时间**（取非 `warning.*` 字段的 `tsTssReceivedUtc` 最大值；缺接收时间时退回 `tsCarSentUtc`），**不是 HA 轮询时间**；停车时它保持不变，车辆上报新数据后才前进。`健康·车辆上报时间` 则取 VHR 健康报告非 `warning.*` 字段的 `tsCarSentUtc` 最大值，表示这份健康报告的车辆上报快照时间；查询 VHR 本身不会触发新状态上报。
>
> 位置接口偶尔返回 `204`（本轮没有位置内容）时，集成会保留最后一次有效坐标（重启后也会从 HA 存储恢复），并在 `device_tracker` / `位置·地址` 的 `position_stale` 属性标 `true`；不会直接把 tracker 变成 `unknown`。
>
> oneapp 偶尔返回 `collectTime` 早于当前 `position_ts` 的历史点时，集成按 `position_ts` 比较并保留当前较新位置，手动刷新和轮询都不会让 tracker 回退到旧值；`/cf` 回退位置也执行同样的时间保护。
>
> `原始状态` 诊断实体的 `raw_response` 属性保留 `/status` 的原始 JSON（`StoredVehicleDataResponse`），并附 `raw_field_count`；不再提供扁平 `textId -> value` 属性。
>
> 健康报告来自云端 VHR 历史报告。warning 早于报告时间视为旧告警；当前只对已确认的轮胎/车灯等编码做系统映射，未收录的 warning 仍计入告警数；有当前告警时「健康·状态」会显示告警代码与分类（未收录的显示为「未归类」），完整明细在实体属性 `warnings`。无当前告警时评分为 100；有当前告警时不估算扣分，评分显示 unknown。
>
> 车身开闭字段按 `id` 区分左右/前后，映射参考开源 [ioBroker.vw-connect 字段表](https://github.com/Sneak-L8/ioBroker.vw-connect)（`OPEN_STATE_*`、`STATE_*_WINDOW`、`LIGHT_STATUS`），并用实车状态交叉核对。逐项 id 表与置信度见私有工作区文档。

## 安装

HACS → 自定义仓库 → 添加 `https://github.com/hotkong/ha-fawvw-cn` → 安装「一汽大众车况」；重启 Home Assistant 后，在「设置 → 设备与服务 → 添加集成」搜索「一汽大众车况」。

手动安装：把 `custom_components/fawvw_cn/` 复制到 HA 的 `/config/custom_components/` 并重启。依赖：无（仅用 HA 自带的 aiohttp / voluptuous 等）。

## 协议参数

从 **v0.3.0** 起，**Client ID 已内置于集成**（App 4.29.0 的全局固定值，所有用户相同，不是个人凭据），不需要填写。添加集成时只需在「高级」里填写 **App signing secret** 一次；其他参数均可选：

| 字段 | 必填 | 含义 |
|---|---|---|
| Client ID | 已内置 | mbboauth 请求头 `X-Client-Id`；App 4.29.0 的全局固定值。v0.3.0 起无需填写 |
| App signing secret | 是（首次添加） | oneapp-api 的 `x-fawvw-sign` 签名密钥（PBKDF2-HMAC-SHA256 + HMAC-SM3 用）；之后 reauth 沿用条目里的值 |
| VRF private key | 否 | 可选增强：App 发短信时生成 `securityCode` 的 RSA 私钥（PKCS#8 base64）。填了它且表单里验证码留空 → 集成自己发短信；不填则照旧在 App 里点「获取验证码」。本仓库不内置 |
| App Did | 否 | 形如 `VW_APP_<型号>_<设备串>_Android12_4.29.0`；留空会按安装自动生成。若短信登录失败，填「发验证码那台 App」的 Did |

这些值（除已内置的 Client ID）需要从对应版本的官方 App 中提取（本项目按 App 4.29.0 适配）；App 升级后可能需要重新获取。请勿把它们提交到公开仓库、群聊或 Issue。

> 已实测 App 4.29.1 的签名密钥与 4.29.0 相同，用 4.29.1 获取的验证码也能正常登录；集成请求头仍按 4.29.0 发送。若登录能通过、只是后面的车况接口报错，通常不是 App 版本或签名密钥的问题。

### 协议参数去哪里取（只指路，不含密钥值）

详细提取过程、验证方法和排错见 [`docs/obtaining-parameters.md`](./docs/obtaining-parameters.md)。

- **App signing secret**：不在网络流量里，需要分析 App 4.29.0 的 `libnative-lib.so`，从 `getSignAuthSecretKey` 的解密逻辑提取；本项目不提供现成的自动提取工具。
- **App Did**：抓 App 请求的 `Did` 头，形如 `VW_APP_<型号>_<设备串>_Android12_4.29.0`；也可以先留空让集成生成，短信登录失败时再填「发验证码那台 App」的 Did。
- **VRF private key（可选）**：同一 native 库里 `getSafeKey` / `getSafeVrfKey` 解密出的一段 Base64（PKCS#8 RSA 私钥，2048 位）；提交发码时用它生成 `securityCode`。不填也能用：照旧在官方 App 里点「获取验证码」即可。
- **背景参考**：`hytaoist/faw-vw-auto`（已归档，旧登录接口）、`its-me-prash/vwgroup-connect-ha`（欧盟 VAG，仅架构参考，中国区不适用）。
- App 有加固与证书固定，普通代理抓包通常看不到明文业务请求；提取需要能读取自己 App 私有数据 / native 库的调试环境。请只操作自己的账号和车辆。

## 登录与续期

- 登录方式只有一种：**手机号 + 短信验证码**。首次添加时还需在「高级」填 App signing secret；取验证码有两种方式：
  - **默认（App 取码）**：在官方 App 里点「获取验证码」，把收到的验证码填进表单（单屏一步登录）；
  - **可选（集成发码）**：在「高级」里填 VRF 私钥、验证码留空 → 提交后集成自己发短信，下一步填验证码。
- 登录和之后的小时级 token 续期由集成完成。
- 登录后拿到 `idToken`，再换 MBB `access_token`（1 小时）+ `refresh_token`（约 5.5 个月）。
- `refresh_token` 过期/失效（HTTP 400/401/403）→ HA 自动进入重新认证；**reauth 默认只显示手机号 + 验证码**，Client ID 已内置，签名密钥、Did、VIN、轮询沿用条目；登录失败会回到完整表单，并在「高级」里允许修正 Did 和签名密钥；成功后更新原条目并 reload，不需要删除集成。
- 登录失败会按原因给出不同提示（验证码/频率、签名参数、账号未被 MBB 识别、idToken 或 MBB 换票失败、车联网服务未开通/已到期）；详细响应仍在 HA 日志的 `fawvw:` 行里。
- 已有条目时再次提交添加表单会**就地更新**，不会产生重复实体。
- 若在手机 App 里用同一账号重新登录，可能把 `refresh_token` 顶成 `invalid_grant`；此时在 HA 里重新认证一次即可。

## 常见报错

### 添加时提示「连接失败或车况接口返回错误」或车联网服务不可用

这是登录流程最后一步（取车辆列表 / 校验 `/status`）的错误提示，通常说明验证码登录和 `x-fawvw-sign` 签名已经通过，问题在账号/车辆的车联网服务或网络。具体原因看 HA 日志里的 `fawvw:` 行：

- 日志出现 `status check failed: status HTTP 403`，响应含 `mbbc.rolesandrights.unknownService` / `The service: statusreport_v1 for VIN: ... could not be found.`：该 VIN 没有可用的 `statusreport_v1` 车联网服务（**服务未开通、已到期，或该车不在服务范围内**）。界面会显示「该车辆的车联网服务未开通、未激活或已到期」（旧版本显示为「连接失败或车况接口返回错误」）。集成无法绕过，需要续费/开通车联网服务；不是 App 版本、签名密钥或验证码问题。已实测：车联网到期时就是这条日志。
- `... unauthorizedNoLicense`：该账号/车辆没有有效且已激活的 license，同样是服务/许可问题，界面会显示同一句车联网服务提示。
- `status connection failed` / `timeout`：HA 所在网络访问 `mal-3a` / `fal-3a` 失败，检查 DNS、代理、IPv6 等。
- `vehicles HTTP ...` / `status HTTP 404`：VIN 或接口基址问题；VIN 留空时默认取账号下第一辆车，多车账号请确认有车联网服务的是哪辆。

需要定位时临时打开日志（重启后复现一次）：

```yaml
logger:
  default: warning
  logs:
    custom_components.fawvw_cn: debug
```

> 看到「连接失败或车况接口返回错误」时请先看日志，不要先换 App 安装包或重新提取签名密钥；如果已是车联网服务提示，则无需再排查密钥/验证码。

## 选项

| 选项 | 说明 |
|---|---|
| 轮询间隔 | 默认 **300 秒**（60–3600 秒）；车辆会休眠，不建议过短 |
| 逆地理编码 | `auto` / `amap` / `osm` / `none`；`auto` = 有高德 Key 用高德，否则 OSM |
| 高德 Web 服务 Key | 选 `amap` 或 `auto` 且想用高德时填写（不是 JS API Key） |

- 车辆 VIN 在添加时的「高级」里可选；留空自动取账号下第一辆车。
- 位置接口返回 GCJ-02，集成转成 WGS-84 后交给 HA 地图；原始坐标保留在 `device_tracker` 的 `gcj02` 属性里。
- 实时位置来自 `GET https://oneapp-api.faw-vw.com/mycar/car-networking/carfinder/v1/get-gps-list`；登录/重新认证时保存的 oneapp `accessToken` 用于请求，服务端会在响应头 `Authorization` 下发新 token，集成会自动更新并写回；集成先试 Bearer、失败再试裸 token；没有 token 或请求失败时仍用 `/cf` 停车位置。
- 地址只按坐标变化时解析并缓存；失败后 1 小时再重试，不阻塞车况更新。
- 所有 HTTPS 请求都校验证书，不提供关闭校验的开关。

## 已知限制

- **只读**：没有门锁、空调等控制；车身开闭与门锁状态只做展示。
- **单辆车**：当前配置条目只跟踪一个 VIN（多车尚未实现）。
- 燃油车字段已实测；纯电/混动字段与能力集可能不同。
- 健康报告的 warning → 系统映射尚未完全还原；有当前告警时评分不做估算（unknown）。
- 部分车况字段在车辆休眠时不更新（接口返回上次采样值）；`fawvw_cn.request_status` 已在驻车状态验证可触发新状态上报，行驶中尚未验证。
- 逆地理编码依赖 OSM/高德；OSM 在国内的地址精度一般。
- 实时定位依赖 oneapp token；当前 App 的 `refreshToken` 为 `null`，续期依赖响应头下发的新 token（集成已接住并写回，实际长期效果待验证）。旧条目若未保存过 oneapp token，需要重新认证一次才会启用实时定位。

## 隐私与免责

- 集成不内置账号、密码、VIN、手机号、token、App 签名密钥、VRF 私钥或设备 Did；这些只保存在你自己的 HA 配置条目里。Client ID 是 App 4.29.0 的全局固定值，已内置于代码。
- 诊断导出已脱敏，不输出 token / VIN / 手机号；签名密钥、VRF 私钥只输出 set/missing。
- 协议参数、接口与签名算法随 App 版本可能变化；升级 App 后可能需要更新适配。
- 复刻 App 云接口可能违反厂商用户协议，仅供个人学习与自用；请勿用于商业用途，也请勿公开分发任何账号凭据。使用风险自负。

## 许可

MIT，见 [LICENSE](./LICENSE)。
