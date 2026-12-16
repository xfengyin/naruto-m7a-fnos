# 面板接口契约 v1.2（2026-12-16 15:30 增补入口路径前缀与 socket 属组；11:45 增补 `auth.mode`；11:15 首版定稿）

适用：`panel/` 前端与 `src/naruto_fnos/panel` 后端。前后端**都按本文件实现**；改字段必须先改本文件。
与既有设计文档的关系：本文细化 `March7thAssistant-fnos-port-design.md` §2.12（端口）与 §5.8（面板接口），
并取代 §5.8 里的旧命名（`/api/login/qr`→`/api/qr`+`/api/qr/image`、`/api/frame/latest`→`/api/live`、
`/api/settings`→`/api/config`）。

## 0. 通用约定

- 全部接口同源、相对路径：`BASE = (config.base_path || "") + "/api"`，不得硬编码 host/端口。
- **入口路径前缀（网关形态）**：平台网关转发 `/app/<appname>/...` 时**不剥前缀、原样交给应用**；面板必须同时接受根路径与带前缀路径，`base_path` 由服务端下发（网关形态固定为 `/app/<短横线名>`）。细则见 §1.1。
- 认证：cookie `naruto_session`（不叫 `m7a_session`）。**是否要求认证取决于 `auth.mode`（见 §8），不是无条件**：`off` 下任何请求都不 401；`local_only` 下只对「非本机直连」的请求 401；`always` 下全部 401（`/api/auth/login` 除外）。未通过时为 `401 {"error":{"code":"unauthorized"}}`。
- **反 CSRF（所有模式、所有方法通用）**：非 GET 请求必须带请求头 `X-Naruto-Request: 1`，缺失 → `403 missing_request_header`；带 `Origin` 且不属于允许来源（自身回环 origin，或经 FNOS 入口时的同源 origin）→ `403 origin_rejected`。响应**永不**返回 `Access-Control-Allow-Origin`。理由：免密后没有 cookie 可被 CSRF 利用，但恶意网页仍可对 `127.0.0.1:18765` 发跨站表单 POST；自定义头无法被跨站表单伪造，且预检拿不到 CORS 许可。
- 错误信封统一：`{"error":{"code":"<snake_case>","message":"<中文可读>"}}`，HTTP 4xx/5xx。
- 时间统一 ISO 8601 带时区（`2026-12-16T11:15:00+08:00`）。
- 浏览器侧不存会话/密码（禁止 localStorage/sessionStorage/document.cookie）。

## 1. 端口与入口（定稿）

| 决策 | 定稿 |
| --- | --- |
| 用户能否在面板改端口 | **能**（用户口径「面板设置里由用户修改」），前提是入口与端口解耦 |
| 解耦方式 | `app/ui/config` 入口用 socket 网关（`gatewaySocket`+`gatewayPrefix=/app/com-naruto-fnos`），入口不再依赖端口 |
| 何时不可写 | 阶段 5 若 socket 网关实测不通、退回 `${port}` 入口（`entry_mode="port"`），则**面板端口只读**，改端口只在「应用中心 → 配置」 |
| 谁决定 | 服务端以 `panel.port_editable` 下发；前端**只读该布尔值**决定显示输入框还是指引，不硬编码 |
| 默认推荐端口 | `18765`（实测本机空闲、不在 `/etc/services`、不在保留清单） |
| 权威存储 | 数据目录 `settings.json`（`$TRIM_PKGVAR/settings.json`），原子写（tmp+rename，0644） |
| 首次默认值来源 | `wizard/config` 的 `port` 字段（`initValue: 18765`），安装/配置回调写入 `settings.json` |
| 冲突 | **不静默换端口** |
| socket 属组 | `0660 <运行用户>:www-data`（网关进程身份 `www-data`，先例 `cn.scnet.client` 为 `660 root:www-data`）；改组失败或组不存在时兜底 `0666` 并在 `panel-events.log` 记一行，**不静默** |

### §1.1 入口路径前缀与 socket 属组（网关形态，2026-12-16 15:30 增补）

平台 `trim_http_cgi` 把 `/app/<appname>/...` 原样转给应用，**不剥前缀**（已装 ClaudeCode、meowtv 同形），所以只认根路径的面板会返回 404/白屏。这是 0.1.2 入口打不开的根因之一，现已固定为以下契约：

**平台前缀命名约定（0.1.3 真机 Not Found 真根因，2026-12-16 15:48 定稿）**：FNOS 网关（`trim_http_cgi`，注册数据源为应用中心 `entry` 表，`source [sacentry]`）对带点 appname 的前缀一律用**短横线**，点号不被注册——`com.tencent.tgpa.turborxnas → /app/com-tencent-tgpa-turborxnas`、`cn.scnet.client → /app/cn-scnet-client`、`deepseek.harness → /app/deepseek-harness`（本机 15:11/15:41 两次全量重扫注册行实证）。**0.1.2/0.1.3 用点号 `/app/com.naruto.fnos`，trim_sac 解析 `ui/config` 时 gateway 字段为空（entry 表 `gateway_socket=''`、`gateway_prefix=''`），CGI 无 upstream 可注册 → 门户请求被 CGI 返回 Go 默认 404「Not Found」，请求根本到不了面板**。定稿：

- **`app/ui/config`**：`gatewayPrefix: /app/com-naruto-fnos`、`url: /app/com-naruto-fnos/`（**带尾斜杠**，仿 tgpa/fnmedia-ext；顺带消除相对路径基准问题）。
- **代码常量**：`gateway.GATEWAY_PREFIX = "/app/com-naruto-fnos"`（显式写死短横线，不得用 `APPNAME` 点号推导）；`base_path` 跟随下发。
- **不保留点号兼容**：平台层点号永远 404，直连层也统一只认短横线，旧书签/缓存自然失效，不留双前缀攻击面。
- **entry 表刷新**：`ui/config` 变更后必须「应用中心卸载 → 重装」让 trim_sac 重新解析写入 gateway 字段（升级不保证重写）；装完等 CGI 下一次全量重扫（约 30 分钟）或手动触发。
- **`spike:true` 遗留**：`install_state.json` 的 `spike`/`note` 字段是 spike 包安装脚本写入的非平台字段（已装 tgpa 等无此字段），不影响网关注册；0.1.4 起不再写入，升级时清理。

- **前缀归一化只有一处**：`PanelHandler._normalized_path()` 剥一次 `gateway.GATEWAY_PREFIX`（= `/app/com-naruto-fnos`，唯一来源 `src/naruto_fnos/gateway.py`）；`do_GET`/`do_POST`/`do_PUT` 与全部静态资源统一走它，因此根路径与带前缀路径都返回 200。
- **无尾斜杠入口必须 301**：`GET/HEAD /app/com-naruto-fnos`（精确等于 `GATEWAY_PREFIX`、不带 `/`）→ `301 Location: /app/com-naruto-fnos/`。原因：`index.html` 的资源与接口用相对路径，无尾斜杠时浏览器解析到 `/app/assets/*` 而 404（2026-12-16 15:36 真机实测：入口 Not Found 根因）。只服务端一行，不重打前端；非 GET 不跳转，CSRF/认证语义不变。
- **`base_path` 由服务端下发**：网关形态固定为 `/app/com-naruto-fnos`；前端用 `BASE = (cfg.base_path || "") + "/api"`，不得硬编码前缀，也不得假设 `base_path` 为空。
- **带前缀不得放宽安全**：认证与 CSRF 按归一化后的方法与路径判定；带前缀的非 GET 缺 `X-Naruto-Request: 1` 仍 `403 missing_request_header`；unix 传输下的心跳仍 `403 heartbeat_local_only`；`local_only` 仍把 unix 传输判为非本机直连。
- **自检门禁（对偶）**：`GET /` 与 `GET /app/com-naruto-fnos/` 均 200；`GET /api/config` 两种路径均 200 且 `base_path` 一致；带前缀的 `POST /api/auth/mode` 缺 CSRF 头 → 403。去掉前缀归一化必须变红（`tests/test_gateway_prefix.py` + `scripts/` 自检）。
- **socket 属组**：`0660 <运行用户>:www-data`；无法改组时自动退回 `0666` 并记日志。测试与验收同时接受 `0660` 与 `0666` 两种形态。

### GET /api/config

```json
{
  "panel": {
    "port": 18765,
    "running_port": 18765,
    "recommended_port": 18765,
    "min_port": 1024,
    "max_port": 65535,
    "reserved_ports": [22,80,443,3000,3100,5000,5666,5667,6099,8000,8080,8088,8090,8888,9000,9090,32400],
    "bind_host": "127.0.0.1",
    "needs_restart": false,
    "port_editable": true,
    "port_source": "panel",
    "port_error": null,
    "entry_mode": "socket"
  },
  "auth": {
    "mode": "off",
    "passwordless": true,
    "modes": ["off", "local_only", "always"],
    "upgrade_requires": "admin_confirm",
    "downgrade_requires": "auth"
  },
  "lan": { "enabled": false },
  "base_path": "/app/com-naruto-fnos",
  "version": "0.1.4"
}
```

- `port_editable`：`entry_mode=="socket"` → `true`；`entry_mode=="port"` → `false`。
- `port_source`：`"panel"`（面板可写）/ `"appcenter"`（只读，改端口在应用中心）。
- `needs_restart`：**服务端维护**，等价于 `port != running_port`（前端不得自行推断）。
- `port_error`：`null` 或错误码（同 §2），用于把「期望端口起不来」回显给仍能从旧端口打开面板的用户。
- `entry_mode`：`"socket"`（默认）或 `"port"`（阶段 5 实测后的回退），由 `settings.json` 的 `entry.mode` 决定，改动不改代码。

### PUT /api/config/panel

请求 `{"port": 18767}`。

| 状态 | 返回 |
| --- | --- |
| 200 | `{"panel":{…同 GET…},"needs_restart":true}` |
| 400 | `port_invalid` / `port_out_of_range` / `port_reserved` |
| 403 | `port_read_only`（`entry_mode=="port"` 时，改端口须在应用中心） |
| 409 | `port_in_use`（先 `127.0.0.1:<port>` bind 测试，失败即拒，不落盘） |

写入顺序：类型/范围 → 保留清单 → bind 测试 → 原子写 `settings.json` → 置 `needs_restart=true`。任一步失败**不落盘**。

### 端口被占用时的用户操作路径（写清给前端与文档）

- **可写模式（socket 入口）**：面板提示「端口 8080 被占用，请换一个；不会自动改端口」→ 用户换端口 → 提示「需要重启服务才生效：FNOS 应用中心 → 火影日常小助手 → 停止 → 启动」。入口是 socket 网关，改端口不影响入口。
- **只读模式（port 入口）**：面板只展示当前端口与指引「改端口：FNOS 应用中心 → 火影日常小助手 → 配置 → 端口」；用户保存后 `config_callback` 先 bind 测试：可用 → 写 `settings.json` 并重启面板；**不可用 → 不覆盖配置**，写 `logs/port-error.log`（只含期望端口与错误码，无密钥），应用继续用旧端口，`/api/config.panel.port_error=E_PORT_IN_USE`。

## 2. 错误码总表

| code | 场景 |
| --- | --- |
| `unauthorized` | 未认证/会话失效 |
| `port_invalid` | 非整数 |
| `port_out_of_range` | 不在 1024–65535 |
| `port_reserved` | 命中保留清单 |
| `port_in_use` | bind 测试失败（**不自动换端口**） |
| `port_read_only` | 只读模式下的写尝试 |
| `config_invalid` | 配置文件不可解析（已回落默认并上抛提示） |
| `scan_pending` | 二维码已被扫描、等待确认，禁止换码 |
| `qr_consumed` | 本码已被使用/已失效 |
| `refresh_rate_limited` | 换码过于频繁（≥1 次/5 秒） |
| `not_ready` | 游戏层未就绪，无实时画面 |
| `no_frame` | 有会话但暂无帧（尚未取到首帧） |
| `busy` | 已有一轮在执行 |
| `layer_blocked` | 该层处于 blocked，需人工处理 |

## 3. 两层会话：GET /api/session

```json
{
  "server_time": "2026-12-16T11:15:00+08:00",
  "start_layer": {
    "state": "ready",
    "reason": null,
    "last_ok_at": "2026-12-16T11:02:11+08:00",
    "expires_at": "2026-12-16T13:02:11+08:00"
  },
  "game_layer": {
    "state": "expired",
    "reason": null,
    "last_ok_at": "2026-12-16T10:40:00+08:00",
    "expires_at": null
  },
  "run": {
    "id": null,
    "state": "idle",
    "current_task": null,
    "started_at": null,
    "finished_at": null
  },
  "next_run_at": "2026-12-17T06:30:00+08:00"
}
```

| 字段 | 类型 | 取值 |
| --- | --- | --- |
| `start_layer.state` / `game_layer.state` | enum | `ready` / `expired` / `signed_out` / `unknown` / `blocked` |
| `reason` | enum\|null | `security_event` / `human_verification` / `state_ambiguous` / `capture_unusable` / `profile_missing`（仅 `blocked` 时非空） |
| `run.state` | enum | `idle` / `running` / `succeeded` / `failed` / `blocked` |
| `run.current_task` | enum\|null | `mail` / `chest` / `sign` / `ramen` |

**「哪层过期就重扫哪层」的表达（定稿）**：两层各自独立带 `state`，**不提供合并字段**。前端规则：
`state=="expired"` 或 `"signed_out"` 的层显示「重新扫码」按钮并注明是哪一层；`state=="blocked"` 显示「需人工处理：<reason 文案>」，**不提供「继续/跳过」**（不绕过，S15/S9 红线）；`unknown` 显示「未检测」。
扫码只建立 START 层；进入游戏后的火影层过期需要用户手动重新进入游戏，面板只提示不代点。

## 4. 二维码

### GET /api/qr

```json
{"layer":"start","state":"waiting_scan","expires_at":"2026-12-16T11:17:00+08:00",
 "ttl_seconds":120,"refresh_count":1,"decode_ok":true}
```

`state`：`pending_scan`（已展示待扫）/ `waiting_scan`（已扫描待确认）/ `expired` / `consumed` / `invalidated`。TTL 自生成起 **≤120 秒**，只在内存，不落盘/日志/备份。

### GET /api/qr/image

`image/png`，`Cache-Control: no-store`；仅 `state in (pending_scan, waiting_scan)` 时 200，否则 `409 {"error":{"code":"qr_consumed"}}`。

### POST /api/qr/refresh —— `scan_pending` 为**强制契约**

| 状态 | 返回 |
| --- | --- |
| 200 | `{"state":"pending_scan","refresh_count":n+1,...}`（旧码立即失效） |
| **409** | `{"error":{"code":"scan_pending","message":"二维码已被扫描，正在等待确认；此时换码会作废本次登录"}}`——**由服务端判定 `waiting_scan`，不依赖前端节流** |
| 409 | `qr_consumed` |
| 429 | `refresh_rate_limited`（≥1 次/5 秒） |

规则：未扫码过期由**服务端定时器自动换码**（前端只展示）；`waiting_scan` 期间任何来源（用户点、定时器、页面重建、多标签页）的换码请求都必须 409。这是安全语义，不是可选项。

### POST /api/qr/release

`204`；离开页面时 `sendBeacon` 尽力而为；服务端记录 `invalidated` 并立即作废该码。

## 5. 实时画面：GET /api/live（定稿：整帧 PNG，不做 SSE/MJPEG）

- 200 → `Content-Type: image/png`，头：
  - `X-Viewport: 1280x720`（页面 viewport）
  - `X-Frame-Rect: x,y,w,h`（内容区 content_rect，用于叠 ROI 边界）
  - `X-Frame-Ts: <ISO8601>`
  - `X-Frame-Id: <整数递增>`
  - `Cache-Control: no-store`
- 409 `not_ready`（游戏层未就绪）；409 `no_frame`（有会话但暂无帧）。**现有前端用的 `409 not_ready` 保留，`no_frame` 为新增细分码。**
- 频率：服务端最多 1 fps 供帧，客户端按 `X-Frame-Id` 去重；掉帧不排队、不补发。

**为什么不定 SSE/MJPEG**：① FNOS 反代（`trim_nginx` → `trim_http_cgi`，`proxy_read_timeout 300s`）对长连接不友好，断流无重连语义，面板会出现「卡住但不知情」；② S13b 要求每帧脱敏，整帧 PNG 每帧只做一次脱敏最好验证，流式反而要保证每一帧分片都已被处理；③ 1 fps 与 spike 实测 `Page.captureScreenshot` P50≈185 ms 匹配，带宽单用户足够；④ 前端已按整帧实现并通过真浏览器验证。后续若确需更低延迟，再加 `?sse=1` 可选通道，不属阶段 2。

## 6. S10 锚点：阶段 2 只定接口与命名，真值阶段 5 回填

```json
{"schema_version":1,"verified_count":0,
 "anchors":[{"id":"mail_entry","state":"prep","roi_kind":"content","roi":[0.12,0.34,0.08,0.09],
             "source":"prep","verified":false,"verified_at":null,"evidence":null}]}
```

- **定稿 8 个 ID**：`mail_entry`、`mail_claim`、`chest_entry`、`chest_claim`、`sign_entry`、`sign_claim`、`ramen_entry`、`ramen_claim`。
- `notice_close` **不列入**（S9 `announcement` 一律停止、零点击；测试工程师与架构师已确认移出候选）。
- `state`：`unset` / `prep` / `verified` / `rejected`。**阶段 2 只允许 `unset`、`prep`**；`verified` 只能由阶段 5 实机采集回填（≥8/10 命中 + 3 次冷启动每边 ≤2 px），回填必须带 `evidence` 路径。
- `roi` 为一化到 `content_rect` 的 `[u,v,w,h]`（0–1），运行时用当次 `content_rect` 换算；`roi_kind` 固定 `content`（禁止用整图坐标）。
- **红线**：`verified != true` 的锚点**不得用于任何点击**（S7 零点击/防护），只能只读展示。

## 7. 其余接口（沿用前端已实现命名）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/tasks` | `order` + `tasks[]`，状态 `pending/running/done/already_done/failed/blocked` |
| POST | `/api/run` | 立即执行一轮；`409 busy` |
| POST | `/api/config/lan` | `{enabled, password?}`，开启需当前密码 |
| GET | `/api/selfcheck` | `secret_files[{name,mode,ok}]`（0600）、`auth{mode,passwordless,risk_notice}`、`bind`、`fnos_entry`、`version` |
| GET | `/api/logs?limit=` | 已脱敏日志 |
| POST | `/api/auth/{login,first-run-ack,password,logout}` | 认证与改密；改密后所有会话立即失效 |
| POST | `/api/auth/mode` | 切换 `auth.mode`；方向性与二次确认见 §8.3 |
| POST | `/api/auth/admin-confirm` | 校验一次性管理确认码（供加严操作放行）；`{code}` → `200`/`403 admin_confirm_required`/`429 confirm_locked` |

`fnos_entry.reachable`：三态 `true/false/null`，**由后端探测**，阶段 2 只允许返回 `null`（未检测），阶段 5 实测后填真值；**不得把 `null` 显示成「可用」**。

## 8. 认证模式 `auth.mode` 与免密边界（2026-12-16 11:45 定稿）

用户 2026-12-16 11:37 要求「面板登录密码给我取消掉」。定稿：**出厂默认免密（`off`）**，认证代码路径一律保留、改为可开关，三态由配置 `auth.mode` 控制。

### 8.1 三态定义

| 值 | 语义 | 401 规则 |
| --- | --- | --- |
| `off`（默认） | 免登录 | **不产生 401**（除显式 `always` 语义外的所有接口直接放行） |
| `local_only` | 仅**本机直连**免密；经 FNOS 入口 / 反代 / 远端进来的请求要求密码 | 非本机直连且无有效会话 → 401 |
| `always` | 一律要求密码 | 除 `/api/auth/login` 外全部 401 |

`initial_password.txt`、`auth.json` 仍必须 **0600**，`harden_secret_files` 保留；生成初始密码的逻辑保留（`always`/`local_only` 需要它）。

### 8.2 `local_only` 如何判定「本机直连」（不可绕过，宁严勿宽）

**不能用 `REMOTE_ADDR == 127.0.0.1` 单独判定**：面板只监听 `127.0.0.1`，FNOS 反代（含 socket 网关）连过来时源地址同样是回环，会把远端用户误判成本机。判定必须四条件**同时成立**，任一不满足即视为远端（要求密码）：

1. **传输层不是 unix socket**（socket 网关进来的一律算远端）；
2. `REMOTE_ADDR` 经 IPv4 映射归一后 `.is_loopback` 为真（`::ffff:127.0.0.1` 归一为 `127.0.0.1`）；
3. **没有任何反代痕迹头**：`X-Forwarded-For`、`X-Real-IP`、`Forwarded`、`X-Forwarded-Host`、`X-Forwarded-Prefix`、`CF-Connecting-IP` 任一存在即判远端；
4. `Host` 头主机部分是回环字面量（`127.0.0.1`/`localhost`/`::1`）且端口等于当前 `running_port`；若带 `Origin`，其主机也必须是回环字面量。

安全性论证：远端攻击者无法伪造上述条件——要让 TCP 源地址成为回环、且不带任何反代头，他必须先能在 NAS 本机执行进程；此时免密本来就是设计预期。反代头只能让判定**更严**（降级为要求密码），不能用来换取免密，因此不存在伪造升级路径。**任何解析失败、未知来源、缺头 → 要求密码**。

```python
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
PROXY_HEADERS = (
    "x-forwarded-for",
    "x-real-ip",
    "forwarded",
    "x-forwarded-host",
    "x-forwarded-prefix",
    "cf-connecting-ip",
)


def is_local_direct(req) -> bool:
    if req.transport == "unix":  # 1
        return False
    try:
        ip = ipaddress.ip_address(req.remote_addr)  # 2（含 ::ffff: 归一）
    except ValueError:
        return False
    if not ip.is_loopback:
        return False
    if any(h in req.headers for h in PROXY_HEADERS):  # 3
        return False
    host, _, port = req.headers.get("host", "").rpartition(":")  # 4
    if host.strip("[]") not in LOOPBACK or port != str(cfg.running_port):
        return False
    origin = req.headers.get("origin")
    if origin and urlparse(origin).hostname not in LOOPBACK:
        return False
    return True


def require_auth(req):
    m = cfg.auth_mode
    if m == "off":
        return  # 免密
    if m == "local_only" and is_local_direct(req):
        return
    if req.session_valid():
        return
    raise Http401("unauthorized")
```

### 8.3 敏感操作的二次确认（防止免密被用来「锁死」或「开门」）

免密只免除「登录态」，不免除危险操作的护栏。按**方向性**分档：

| 操作 | `off`（免密）下 | 有密码模式下 |
| --- | --- | --- |
| 执行一轮 / 立即执行（`POST /api/run`） | 放行（保留 `409 busy` 互斥、单轮 30 分钟上限） | 需认证 |
| 看实时画面 / 日志 / 二维码 | 放行（脱敏与不落盘照旧） | 需认证 |
| **加严**：`off→local_only/always`、改端口（`PUT /api/config/panel`）、开 LAN | **需要一次性管理确认码**（本机直连可免） | 需认证 |
| **降级**：`always/local_only→off`、关 LAN | **必须已认证** `403 auth_required`（不能把已上锁的门被别人打开） | 需认证 |

- **一次性管理确认码**：首次启动生成 16 字节随机码，写入 `$TRIM_PKGVAR/admin_confirm.txt`（0600，不读不改内容进日志），并在首启页展示一次；用户可留档。校验用常量时间比较；连续 5 次失败锁 60 秒 → `429 confirm_locked`。忘记时：应用中心「配置」勾选重置（`config_callback` 收 `reset_admin_confirm=1` 重新生成），或删除该文件后重启（需本机权限）。这条同时挡住「远端随手一个 POST 把用户锁死」和「远端悄悄把面板暴露到 LAN」。
- `POST /api/auth/mode`：请求 `{"mode":"always","password":"...","admin_confirm":"..."}`。加严在 `off` 下只认 `admin_confirm`（或本机直连）；降级必须 `password` 有效。成功返回新 `auth` 对象。
- 免密**不等于**放开输入类动作：仍然不提供任何「点游戏/继续/跳过」入口（S7/S9 红线不变）。

### 8.4 风险告知（三处必须，且不可关闭）

1. **启动日志**（warn 级，每次启动一行）：`WARN auth.mode=off: 面板免密——任何能打开该入口的人都能操作本应用（含执行任务、看实时画面）。`
2. **自检页** `GET /api/selfcheck.auth`：`{mode, passwordless, risk_notice}`；`passwordless=true` 时 `risk_notice` 非空，前端必须常驻展示，**不得折叠成一次性弹窗**。
3. **README 顶部**独立「安全提示：默认免密」段，写明：面板可经 FNOS 入口远程打开；免密下任何能打开该入口的人都能操作本应用；如需限制请在设置页切到 `local_only`/`always`（切回有密码需要管理确认码）。

### 8.5 前端需按此实现的判定（伪代码）

```js
const cfg  = await api.get("/api/config");            // 已有 base_path
const BASE = (cfg.base_path || "") + "/api";

// 免密常驻提示（概览 + 自检，两处都要，不可关闭）
if (cfg.auth.passwordless) banner.persist("当前免密：任何能打开该入口的人都能操作本应用");

// 所有非 GET 一律加头；缺了服务端会 403
await fetch(BASE + "/run", {method:"POST",
  headers:{"Content-Type":"application/json","X-Naruto-Request":"1"}, body:"{}"});

// 端口页：只按服务端字段决定形态，不硬编码
cfg.panel.port_editable ? renderPortEditor()          // 保存前服务端 bind 测试，409 → 提示换端口
                        : renderPortReadonly(cfg.panel.port);  // 显示「应用中心 → 配置 → 端口」指引

// 加严操作：mode=off 且非本机直连时先要确认码
if (cfg.auth.mode === "off" && cfg.auth.upgrade_requires === "admin_confirm")
  askAdminConfirmBefore(["/api/auth/mode", "/api/config/panel", "/api/config/lan"]);
```
