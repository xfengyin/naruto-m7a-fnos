# 网页面板（Web UI）

火影日常小助手 · FNOS 版的控制面板前端（#12 面板改造落地）。
**纯静态 ES module，无构建步骤、无第三方依赖**：FPK 里直接下发这些文件，
FNOS 上不需要 Node/npm，CI 也不需要前端构建流水线。

```
panel/
├── index.html        主面板（概览 / 任务 / 画面·扫码 / 日志 / 设置 / 自检）
├── login.html        登录页
├── first-run.html    首次启动：初始密码只显示这一次
├── assets/
│   ├── style.css     样式（浅色/深色自适应，移动端可用）
│   ├── api.js        唯一 API 客户端 + 接口契约
│   ├── ports.js      端口校验纯函数（服务端仍有最终判定权）
│   └── app.js        路由、状态机展示、二维码与画面刷新
└── dev/
    ├── mock_api.py   本地假后端（不进 FPK、不进 CI 门禁）
    ├── ports_test.mjs 端口校验单测（node --test）
```

## 设计约束（来自群目标，均为硬要求）

1. **端口不写死**：面板端口来自数据目录配置，设置页可改；推荐默认值由服务端下发；
   端口被占用时明确报错，**不静默换端口**；改端口后必须提示「需重启服务生效」。
2. **只绑 127.0.0.1，远程经 FNOS 入口**：前端不写死 host/端口，全部相对路径，
   以便经 FNOS 应用中心入口（含 FN Connect）反代访问。
3. **强制初始密码**：初始密码只在 `first-run.html` 显示一次；改密后所有会话立即失效。
4. **二维码短时、只在内存**：TTL ≤120 秒；离开页面/切后台即请求失效；
   未扫码过期自动换码，**已扫描待确认期间不换码**（否则会作废用户正在确认的登录）。
5. **不绕过任何验证**：界面只展示状态，未知界面显示为「需要用户处理」，不提供"继续/跳过"。
6. **不在浏览器侧存敏感信息**：不用 localStorage / sessionStorage / document.cookie。
7. **只读监看**：面板可以看状态、日志、脱敏截图，**不承担游戏操作**；
   所有游戏内点击由设备驱动层（`src/naruto_fnos/driver/`）完成，UI 上没有"点游戏"的入口。

## 接口契约（字段名待架构师定稿，`assets/api.js` 是唯一取值处）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/session` | 两层会话：`start_layer`（START）、`game_layer`（火影）、`run`、`next_run_at` |
| GET | `/api/tasks` | `order` + `tasks[]`，状态 `pending/running/done/already_done/failed/blocked` |
| POST | `/api/run` | 立即执行一轮；`409 busy` 表示已有执行中 |
| GET | `/api/live` | 实时画面 PNG；响应头 `X-Viewport`、`X-Frame-Rect`；未进游戏返回 `409 not_ready` |
| GET | `/api/qr` | 二维码状态 `state/expires_at/ttl_seconds/refresh_count/layer/decode_ok` |
| GET | `/api/qr/image` | 二维码 PNG（内存图，不落盘） |
| POST | `/api/qr/refresh` | 换码；**已扫描待确认时必须返回 `409 scan_pending`** |
| POST | `/api/qr/release` | 离开页面时释放（`sendBeacon`，尽力而为） |
| GET | `/api/config` | `panel.{port,recommended_port,min_port,max_port,reserved_ports,needs_restart,bind_host}`、`lan`、`version` |
| PUT | `/api/config/panel` | `{port}`；`400 port_invalid/port_out_of_range/port_reserved`、`409 port_in_use` |
| POST | `/api/config/lan` | `{enabled, password?}`；开启需当前密码 |
| GET | `/api/selfcheck` | `secret_files[{name,mode,ok}]`、`password_changed`、`bind`、`fnos_entry`、`version` |
| GET | `/api/logs?limit=` | 日志条目（已脱敏） |
| POST | `/api/auth/login` `/first-run-ack` `/password` `/logout` | 认证与改密 |

### 需要架构师确认的点

1. 上面字段名与错误码是否定稿（前端已按此实现，改名只改 `api.js`）。
2. `/api/qr/refresh` 在 `waiting_scan` 时返回 `409 scan_pending`——**这条必须有服务端保护**，
   否则前端再小心也会在被动作触发时作废用户登录。
3. `GET /api/live` 用「整帧 PNG + 尺寸头」还是 SSE/MJPEG 推流（当前按整帧 1 秒一张实现，
   与 spike 实测 capture P50≈185ms 匹配）。
4. `needs_restart` 由谁维护：改端口后由服务端标记，还是前端根据「保存值与运行值不一致」推断。
5. FNOS 入口反代是否带路径前缀；若带前缀，`api.js` 里所有路径需统一加前缀变量。
6. 自检页 `fnos_entry.reachable` 由后端探测还是由用户手动标记（当前支持 `null`＝未检测）。

## 本地联调（不经真实后端）

```bash
python3 panel/dev/mock_api.py --port 18799            # 默认二维码 TTL 118s
python3 panel/dev/mock_api.py --port 18799 --qr-ttl 6 # 短 TTL，验证过期自动换码
# 浏览器打开 http://127.0.0.1:18799/
```

mock 支持的检查路径：端口黑名单（8080 等 → 400 `port_reserved`）、端口占用（18766 → 409
`port_in_use`）、合法保存（200 + `needs_restart`）、`/api/dev/scan`（模拟已扫码待确认）、
`/api/dev/reset`（回到未获取状态）。

## 自测与 CI

```bash
python3 scripts/check_panel_static.py          # CI 门禁：发布界面不得写死 主机:端口（dev/ 自动豁免）
python3 -m pytest tests/test_panel_assets.py   # CI 门禁：静态检查（无需浏览器）
node --test panel/dev/ports_test.mjs           # 端口校验单测（CI 有 Node 时跑）
```

`tests/test_panel_assets.py` 会拦住这几类回归：写死端口/绝对 URL、`$("id")` 指向不存在的元素、
在浏览器侧存会话、用 `innerHTML` 拼数据、首启页占位被替换成真实密码。
