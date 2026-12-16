# 网页面板（Web UI）

火影日常小助手 · FNOS 版的控制面板前端（#12 面板改造）。
**纯静态 ES module，无构建步骤、无第三方依赖**：FPK 里直接下发这些文件，
FNOS 上不需要 Node/npm，CI 也不需要前端构建流水线。
接口以 [docs/api-contract.md](../docs/api-contract.md) 为准，端口口径见
[docs/port-config.md](../docs/port-config.md)。

```
panel/
├── index.html        主面板（概览 / 任务 / 画面·扫码 / 日志 / 设置 / 自检）
├── login.html        登录页（仅 auth.mode != off 时会出现）
├── first-run.html    首次启动：初始密码只显示这一次
├── assets/
│   ├── style.css     样式（浅色/深色自适应，移动端可用）
│   ├── api.js        唯一 API 客户端：错误信封、base_path、契约常量
│   ├── ports.js      端口校验纯函数（服务端仍有最终判定权）
│   └── app.js        路由、状态机展示、二维码与画面刷新
└── dev/
    ├── mock_api.py      本地假后端（不进 FPK、不进 CI 门禁）
    └── ports_test.mjs   端口校验单测（node --test）
```

## 免密默认（用户 2026-12-16 要求）

出厂 `auth.mode=off`：打开面板**不需要登录**。认证代码路径全部保留，可在
「设置 → 登录保护」里切换：

| `auth.mode` | 含义 | 面板行为 |
| --- | --- | --- |
| `off`（默认） | 一律免密 | 概览顶部常驻红色提示条（不可关闭），自检页「认证模式」一项标红 |
| `local_only` | 本机直连免密，经 FNOS 入口/反代进来的请求要密码 | 需要时跳登录页；提示条改为说明该差异 |
| `always` | 任何访问都要密码 | 未登录访问面板直接跳登录页 |

**免密风险必须在界面上说清**：`当前免密：任何能打开该入口的人都能操作本应用（含触发任务、改端口、看画面）`。
文案与后端 `selfcheck.auth_warning` 同源，避免前后端口径不一致。
`initial_password.txt` / `auth.json` 仍强制 0600；自检页只显示权限与"是否已改密"，不显示任何密码内容。

## 端口：按 `port_editable` 驱动，不硬编码

| `entry_mode` | 入口 | 面板端口 | 前端表现 |
| --- | --- | --- | --- |
| `socket`（默认） | socket 网关，入口与端口解耦 | `port_editable=true` | 输入框 + 保存；先本地校验，服务端再做 bind 测试 |
| `port`（阶段 5 回退） | `"port": "${port}"` 跟随应用中心 | `port_editable=false` | 只读展示 + 指引「FNOS 应用中心 → 火影日常小助手 → 配置 → 端口」 |

- `needs_restart` 由服务端给（`port != running_port`），前端不自行推断。
- 端口冲突报 `409 port_in_use`，**不静默换端口**；只读模式下写请求 `403 port_read_only`。
- `port_error` 回显「上次改端口没生效、仍在用旧端口」。

## 接口前缀

`BASE = (config.base_path || "") + "/api"`。启动时先取一次 `/api/config`：
未拿到之前用「相对当前文档的 `api/`」，这样被反代到 `/app/com.naruto.fnos/` 下也能解析；
拿到 `base_path` 后由 `setApiBase()` 显式拼接。**全仓不得出现 `host:port` 字面量**
（`scripts/check_panel_static.py` 会把关，`panel/dev/` 除外）。

## 管理动作与反 CSRF（架构师定稿）

所有**非 GET** 请求统一带 `X-Naruto-Request: 1`（在 `api.js` 的统一入口加，避免逐个接口漏加）；
缺失时服务端 `403 missing_request_header`，来源不被允许时 `403 origin_rejected`。

管理动作按方向性分档：

| 方向 | 动作 | 要求 | 前端表现 |
| --- | --- | --- | --- |
| **加严** | `off → local_only/always`、改端口、开 LAN | 一次性管理确认码（`admin_confirm.txt`，0600，5 次错误锁 60 秒）；本机直连免码 | 先不带码请求，收到 `admin_confirm_required` 弹出确认码框；错码就地提示，最多 3 次 |
| **降级** | `→ off`、关 LAN | 必须已认证 | 未认证时 401 → 跳登录页 |

免密不等于没有护栏：这些动作的判定在服务端（`POST /api/auth/mode`、`PUT /api/config/panel`、`POST /api/config/lan`），
前端只负责把确认码收上来重试，不自行决定放行。

## 交互要点

1. **两层会话**：`start_layer` / `game_layer` 各自判态，只有 `expired`/`signed_out` 给「重新扫码」；
   `blocked` 显示「需人工处理：<reason>」，**不提供继续/跳过**（不绕过验证）。
2. **二维码**：`pending_scan`/`waiting_scan` 才显示图；过期换码由**服务端定时器**负责，
   前端不发换码请求（多标签页/定时器换码会作废用户正在确认的登录）。
   服务端 `409 scan_pending` 时页面保持「已扫描待确认」并提示，不清空、不报错。
3. **实时画面**：整帧 PNG，最多 1 fps；`409 not_ready`（未进游戏）与 `409 no_frame`（正在取首帧）分开提示。
4. **二维码出图**：`GET /api/qr/image`（只有 `pending_scan`/`waiting_scan` 有图）。
   用 `fetch` 取 blob 显示，而不是 `<img src>`：这样 `409 not_ready` 能显示「二维码尚未就绪」占位，而不是破图标。
5. **日志**：`{"entries":[{time,level,source,text}]}`，按级别着色。
6. **浏览器侧不存敏感信息**：不用 localStorage / sessionStorage / document.cookie。

## 本地联调（不经真实后端）

```bash
python3 panel/dev/mock_api.py --port 18799                  # 免密 + 端口可写
python3 panel/dev/mock_api.py --port 18799 --auth always --enforce-auth   # 验证登录页跳转
python3 panel/dev/mock_api.py --port 18799 --entry-mode port             # 端口只读（应用中心）
python3 panel/dev/mock_api.py --port 18799 --base-path /app/com.naruto.fnos  # 反代前缀
python3 panel/dev/mock_api.py --port 18799 --qr-ttl 6                    # 短 TTL 看换码
# 浏览器打开 http://127.0.0.1:18799/（带 --base-path 时打开对应前缀路径）
```

mock 额外提供联调用路径：`POST /api/dev/scan`（模拟已扫码待确认）、`POST /api/dev/reset`；
端口 18766 固定返回 `409 port_in_use`，保留端口返回 `400 port_reserved`。

## 自测与 CI

```bash
python3 scripts/check_panel_static.py          # 发布界面不得写死 主机:端口；目录存在但资产为 0 → 失败
python3 -m pytest tests/test_panel_assets.py   # 静态检查：DOM id、注释噪声、免密提示、端口两态、base_path、二维码换码边界
node --test panel/dev/ports_test.mjs           # 端口校验单测
```

覆盖的回归：写死端口/绝对 URL、`$("id")` 指向不存在的元素、浏览器侧存会话、
用 `innerHTML` 拼数据、首启页占位被替换成真密码、免密提示被做成可关闭、前端定时器触发换码。
