# 架构与代码地图（fawvw_cn v0.3.4）

> 这是当前版本的实现说明；接口与签名细节见项目私有文档（工作区 `docs/集成/一汽大众车况/`）。

## 文件职责

| 文件 | 职责 |
|---|---|
| `manifest.json` | 集成元数据：`domain=fawvw_cn`、`config_flow`、`iot_class=cloud_polling`、`version=0.3.2` |
| `const.py` | 域名、端点、App 版本头、App 4.29.0 的全局 Client ID（`DEFAULT_CLIENT_ID`）、配置项默认值、12 个常规传感器规格（`SENSORS`）、健康报告 6 个系统 + 车身开闭 6 项规格；不内置签名密钥、VRF 私钥或个人 Did |
| `sign.py` | 纯 Python SM3 / HMAC-SM3 + PBKDF2，生成 `x-fawvw-sign`；签名密钥由配置项传入 |
| `oneapp.py` | oneapp-api：验证码登录、用 accessToken 换 idToken、`send_verification_code()` 发短信（securityCode 由 `vrf.py` 生成）、实时位置 `get-gps-list`（Bearer/裸 token 自动回退）与 refreshToken 续期；读取响应头 `Authorization` 下发的新 accessToken（`token_out`）；统一带签名与 App 头（Did/密钥由配置项传入） |
| `vrf.py` | VRF `securityCode`：RSA-PKCS1v15-SHA256 签 `did|timestamp`，包成 protobuf `VRFCode{did,timestamp,sign,version=2}` 再 Base64；私钥是配置项 `vrf_key`，不内置 |
| `api.py` | aiohttp 客户端：mbboauth 换票/刷新、车辆列表、status、position、operationlist userId、VHR 健康报告、VSR 状态上报请求/jobstatus；响应解析（含车身开闭字段映射、`raw_response` 原始 JSON）、GCJ-02↔WGS-84、剩余量取反 |
| `geocode.py` | 逆地理编码：高德 / OSM / auto / none，带缓存、OSM 限速 |
| `coordinator.py` | 300s 轮询；access_token 提前 120s 刷新、401 强制刷新一次；refresh_token 轮换时写回 entry；refresh 失效抛 `ConfigEntryAuthFailed`；oneapp 实时位置优先、失败回退 `/cf`，候选位置按 `position_ts` 做单调保护（旧点不覆盖较新位置）；响应头下发的新 oneapp token 立即写回 entry，位置 204/失败保留最后已知位置并用 `Store` 持久化；缓存 VHR userId 并拉健康报告（失败不影响主车况）；手动 `async_request_status_report` 请求 VSR 状态上报并轮询 jobstatus |
| `config_flow.py` | 添加表单（手机号+验证码，高级折叠：签名密钥/VIN/Did/**VRF 私钥**/轮询间隔；Client ID 使用内置值）；验证码留空且有 VRF 私钥 → 集成发码后进入 `verify_sent`；重新认证默认只填手机号+验证码，高级里可修正 Did/签名密钥，登录失败会回到完整表单而不是卡在验证码页；错误分类并分级记录日志（车联网服务/许可类 403 单独提示为服务不可用）；选项流程 |
| `__init__.py` | setup/unload、按平台转发（sensor/binary_sensor/button/device_tracker）、仅选项变化时 reload；缺少 `client_id` 时回退内置值并写回；删除条目时清理最后已知位置 Store；注册诊断服务 `fawvw_cn.request_status` |
| `entity.py` | 共享 `device_info` + `FawvwEntity` 基类 |
| `sensor.py` | 12 个常规传感器 + 车况·云端接收时间 + 位置·地址 + 原始状态（默认禁用）+ 健康报告 10 个传感器 + 车身·状态汇总 + 行驶状态（oneapp `drivingStatus`） |
| `binary_sensor.py` | 车身开闭汇总 6 个 + 车门/侧车窗明细 8 个二进制传感器：汇总为车门、前舱、后备箱、车灯、车窗、天窗；明细为四门、四侧窗 |
| `device_tracker.py` | GPS 主实体（`_attr_name=None`） |
| `button.py` | 刷新车况（后台任务，挡连点）；请求车辆上报（调用 coordinator.async_request_status_report，60 秒冷却，属性记录 last_request_id / last_status / last_error / last_request_at）；任务启动时立即写状态，in_progress / last_request_at 可见 |
| `services.yaml` | 服务 UI 元数据：`request_status`（请求车辆上报） |
| `diagnostics.py` | 脱敏诊断导出 |
| `strings.json` / `translations/{en,zh-Hans}.json` | 配置流程与选项文案，三份键对齐 |
| `brand/` | 品牌图标 |

## 数据流

```
config_flow（手机号+验证码；或填 VRF 私钥 → oneapp.send_verification_code → 填验证码）
  → oneapp.login_by_verification_code → accessToken
  → 保存 oneapp accessToken / refreshToken 到 entry
  → oneapp.get_id_token → idToken
  → api.exchange_id_token → MBB access_token(1h) + refresh_token(~5.5 月)
  → 取车辆 VIN / 校验 status
  → config entry.data

coordinator（每 300s）
  → 需要时 api.refresh_access（refresh_token 轮换则写回 entry）
  → api.get_status  → parse_status  → status dict（含 raw）
  → oneapp.get_vehicle_gps_list → parse_oneapp_position（GCJ-02→WGS-84）
  → api.get_position → parse_position（GCJ-02→WGS-84）
  → geocode（坐标变化时）
  → operationlist（首次取 userId）→ api.get_health_report → parse_health_report
  → hass.data[DOMAIN][entry_id] → 实体
```

## 实体

- **常规传感器（12）**：`mileage`、`fuel_level`、`range_primary`、`range_combined`、`outside_temp_c`、`oil_level_pct`、`oil_level_l`、`speed`、`oil_service_km`、`oil_service_days`、`inspection_km`、`inspection_days`。`unique_id = <VIN>_<key>`。
- **车况·云端接收时间**（旧名「数据更新」）：云端 TSS 收到主车况快照的时间（取非 `warning.*` 字段的 `tsTssReceivedUtc` 最大值；缺接收时间时退回 `tsCarSentUtc`），不是 HA 轮询时间（diagnostic）。
- **位置·地址**：逆地理编码结果，解析失败时退回 `lat, lon`。
- **原始状态**：`raw_response` 保存原始 `StoredVehicleDataResponse` JSON，`raw_field_count` 给字段数；不再提供 `textId -> value` 扁平属性；diagnostic + 默认禁用。
- **device_tracker**：WGS-84 坐标；属性含 `gcj02`、`address`、`position_ts`、`position_stale`、`position_source`（`oneapp_gps` / `cf_position`）。实时位置失败时回退 `/cf` 并保留最后已知坐标，并持久化到最后位置存储中（重启后也能恢复）；首次即无位置才会是 `unknown`。
- **刷新车况**：手动触发 coordinator 刷新。
- **健康报告（10）**：6 个系统状态（动力/刹车/轮胎/车灯/辅助/舒适，值 `正常/异常`）、评分、状态文案（有告警时显示告警代码与分类）、告警数（属性含告警明细，warning 含 `label`/`category_label`）、`健康·车辆上报时间`（旧名「健康·更新时间」，VHR 报告非 warning 字段最新 `tsCarSentUtc`）。数据来自 `vehiclehealthreport/myreports/.../history`；VHR 查询只读，不触发新状态上报。
- **车身开闭（6 个 binary_sensor）**：车门（四门汇总）、前舱、后备箱、车灯、车窗（四窗汇总）、天窗；`is_on=True` 表示未正常关闭。属性含每个门/窗的物理位置、原始值、锁状态和位置%。
- **具体门窗（8 个 binary_sensor）**：`车门·左前`、`车门·左后`、`车门·右前`、`车门·右后`，以及 `车窗·左前`、`车窗·左后`、`车窗·右前`、`车窗·右后`。门实体属性含锁状态/原始值，窗实体属性含开度/原始值。
- **行驶状态（1 个 sensor）**：来自 oneapp `get-gps-list` 的 `drivingStatus`；状态直接保留 `RUNNING`/`STOPPED`，无 oneapp 位置/已标记 stale 时为 unknown。属性含原始状态、`collectTime`、位置时间和来源。
- **车身·状态**：汇总 `正常关闭/未关闭/未知`，对应 App 弹层标题。

## 约定

- 所有实体归属同一个设备（`identifiers={(DOMAIN, VIN)}`），`has_entity_name=True`。
- 车况接口里 `interval.*` 返回的是**负的剩余量**，解析时取反：未到期为正，超期才为负。
- 温度字段单位是 dK（`/10` 得 °C，再减 273.15）。
- `0xFFFF` 等哨兵值目前未统一处理（部分字段由 `None`/能力集缺失体现）。
