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
