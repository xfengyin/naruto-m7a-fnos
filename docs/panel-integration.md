# 面板真实联调清单（无真实 Chromium 时能测到哪一步）

日期：2026-12-16。目的：把「面板功能」拆成**今天 CI/本机就能验的**与**必须阶段 5 实机的**，
避免把假驱动的绿当成真机可用。

## 1. 现在就能验（假驱动 + 真接口）

| 联调点 | 能验到什么 | 验法 |
| --- | --- | --- |
| 「立即执行」按钮 | 触发 `/api/run` 后 `/api/session.run.state` 立刻变 `running`；并发第二个请求 409 `busy`；结束落 `blocked/failed/succeeded` | `tests/test_run_state_and_probe.py`、`test_run_api.py` |
| blocked 原因展示 | `reason` 原样透出（`anchor_unverified: …` / `layer_not_ready` / `no_frame`），文案明确「本轮未执行任何点击」 | `test_run_api.py::test_run_returns_blocked_with_anchor_reason` |
| 失败即停 | 第 1 个任务 blocked 后，后续任务保持 `pending`，不跳步 | `test_task_flow.py`、`test_run_api.py` |
| 任务页字段 | `already_done` 只认当天、`blocked` 带 reason、状态枚举 `pending/running/done/already_done/failed/blocked` | `test_heartbeat.py::test_task_state_shows_already_done_and_blocked_reason` |
| `/api/live` 帧头 | 帧 PNG + `X-Viewport`/`X-Frame-Rect`/`X-Frame-Ts`/`X-Frame-Id`，几何如实（1280×520 不报 720）；无帧 409 `not_ready`、采集失败 409 `capture_unusable` | `test_app_wiring.py` |
| 两层会话展示 | `/api/session` 两层各自判态、无合并字段；`expired/signed_out` 给「重扫」，`blocked` 只给「需人工处理」 | `test_session_layers.py`、`test_run_state_and_probe.py` |
| 心跳探测 | 心跳更新两层状态（只判态、不点、不自动重登）；探测失败落 `blocked(state_ambiguous)` 且**只探测一次** | `test_run_state_and_probe.py` |
| 二维码出图通道 | 有内存图才 200 `image/png`，无图 409 `not_ready`，失效 409 `qr_consumed` | `test_guards_admin.py` |
| 清理保护 | 审计日志、状态文件、secret 不被清理删除 | `test_retention_protection.py` |

## 2. 必须阶段 5 实机（CI 无浏览器，假驱动证明不了）

1. 真实 Chromium 启动、首帧到达时间、窗口真实尺寸（当前代码按实际 viewport 上报，真值待实测）。
2. 真实扫码：START 层二维码生成/短时流转、`waiting_scan` 不换码在真机上不被定时器作废。
3. 火影层进入与登录观察：两层真实判态的阈值与 reason 归类。
4. 8 个锚点真值回填（`mark_verified(stage="stage5", evidence=…)`），之后 `/api/run` 才可能真的点。
5. 失败停机/blocked 的真实触发（如页面变化导致锚点失效、采集不可用）。
6. FNOS 入口（socket 网关/`${port}`）下从应用中心打开面板、面板内的相对路径与 `base_path` 是否正常。

## 3. 需要前端配合的点（不由后端改前端资产）

1. `POST /api/run` 返回里新增了 `reason`（字符串）与 `message`（人话），请按 `reason` 前缀判断类型（`anchor_unverified:` / `layer_not_ready` / `no_frame`）。
2. `/api/heartbeat` 是 cron 专用接口，面板**不要**调用；心跳返回的 `layers` 只用于日志排查。
3. `/api/session.run.state` 可能在一次轮询里从 `running` 直接变 `blocked`（锚点未验证时），`current_task` 会短暂出现再清空，属正常。
4. `/api/live` 的 409 现在有两种码（`not_ready` / `capture_unusable`），请分开提示；`no_frame` 在 `/api/run` 里出现。
5. 「立即执行」按钮建议在 `run.state == "running"` 时禁用（后端仍会在并发时返回 409 `busy`，前端提示即可）。

## 4. 错误码语义（联调后定稿）

| 场景 | HTTP | code | 前端应做什么 |
| --- | --- | --- | --- |
| 加严类动作未带确认码 | 403 | `admin_confirm_required` | 弹确认码输入框 |
| 确认码填错 | 403 | `confirm_code_invalid` | 保留输入框、提示「码不对」，可重试 |
| 连续错 5 次被锁 | 429 | `admin_confirm_locked` | 停止重试，显示剩余锁定秒数 |
| `/api/run` 已有一轮在跑 | 409 | `busy` | 提示「本轮已在执行」，**只用于真并发** |
| `/api/run` 执行器未装配 | 503 | `executor_unavailable` | 提示「执行器未就绪」，不是并发 |
| 任务因锚点未验证停下 | 200 | —（`state=blocked`） | 显示 `reason=anchor_unverified`，不给继续/跳过 |

## 5. 二维码三态（`/api/qr/image`）

| 状态 | `state` | `/api/qr/image` | 含义 |
| --- | --- | --- | --- |
| 会话层还没产出码 | `pending_scan` | **409 `not_ready`** | 「码还没生成」，不是「等换码」；真图要接 START 会话（真机阶段） |
| 有图可用 | `pending_scan` / `waiting_scan` | **200 `image/png`** | 只在内存，`Cache-Control: no-store` |
| 码已失效/已作废 | `invalidated` / `expired` / `consumed` | **409 `qr_consumed`** | 提示「码已失效，重新获取」 |

- `waiting_scan` 期间 `POST /api/qr/refresh` 必须 **409 `scan_pending`**（服务端判，前端只展示）。
- 当前阶段未接真实登录流，`/api/qr/image` 在 `pending_scan` 下稳定返回 `not_ready`；
  前端应显示占位而不是错误弹窗。

## 6. 网关 socket 的兜底（真机 502 时）

面板在 `$APPDEST/panel.sock` 监听，模式 `0660`（按本机已装应用多数派：ClaudeCode/dianciniu/scnet 都是 0660）。
若真机从应用入口打开仍是 502，**先只改一个常量**：`src/naruto_fnos/gateway.py` 的 `SOCKET_MODE` 改 `0o666`
（`fnmedia-ext` 装了且可用，就是 0666），**不要改监听逻辑、不要改 `ui/config`**。改完递增版本重打包。

## 7. 网关前缀（`/app/com-naruto-fnos`，平台短横线形态）

平台网关**不剥前缀**（实测：`ClaudeCode`、`meowtv` 的 socket 只认 `/app/<name>/`，根路径返回 404）。
**0.1.3 真机事故**：网关对带点 appname 用短横线（tgpa 先例），点号前缀 `/app/com.naruto.fnos`
不被 trim_http_cgi 注册（info.log：`has socket prefix [...] but it is not valid`），门户点开即
网关 404 Not Found，请求到不了面板。

因此（0.1.4 起，架构裁定）：
- `gateway.GATEWAY_PREFIX = /app/com-naruto-fnos`（平台注册形态）；`base_path` 恒为它；
- 面板在**同一个归一化点**（`PanelHandler._normalized_path`）剥短横线前缀；
  **不保留点号前缀兼容**（`/app/com.naruto.fnos` 平台层永远 404、直连层也 404，不留双前缀攻击面）；
- 精确无尾斜杠入口（短横线形态）301 补斜杠，避免相对资源解析错位（Not Found 的另一半）；
- ui/config：`gatewayPrefix=/app/com-naruto-fnos`、`url=/app/com-naruto-fnos/`（带尾斜杠，仿 tgpa）。
- 安装方式：**应用中心卸载 → 重装**（升级不保证 trim_sac 重写 sacentry 的 gateway 字段）；装完等
  CGI 下一轮全量重扫或手动触发，确认出现 `upstream register [/app/com-naruto-fnos]` 注册行才算入口通。

红线：剥前缀**不放宽**认证与 CSRF —— 经网关（unix 传输）仍判非本机直连，写请求仍必须带
`X-Naruto-Request: 1`。

## 8. socket 属组

socket 用 `0660 <运行用户>:www-data`（nginx worker 是 `www-data`；已装 `cn.scnet.client/app.sock`
就是 `660 root:www-data`）。若平台不允许改组或组不存在，自动退回 `0666` 并在
`panel-events.log` 记一行 `gateway socket permissions mode=0o666 (group www-data unavailable)`。
