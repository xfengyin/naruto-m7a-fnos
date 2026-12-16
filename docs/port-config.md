# 面板端口配置（2026-12-16 11:15 架构师定稿）

接口字段与错误码见 [`api-contract.md`](api-contract.md) §1/§2；本条只讲端口策略。

## 已定

- 端口**不是**写死的常量：存在数据目录 `settings.json` 的 `panel_port`（键名与 `config.py` 一致），
  用户在面板设置中修改，改后需重启服务生效。
- 校验规则见 `src/naruto_fnos/config.py`：范围 `1024-65535`；拒绝常见软件/平台端口
  （80/443/3000/5000/8000/8080/8088/8090/8888/9000/9090/32400、Gitea 3100、
  fnOS 应用中心 5666/5667/6099、常见数据库）；先 `127.0.0.1:<port>` bind 测试，失败不落盘。
- 端口被占用时**明确报错并在面板提示用户改端口，不静默换端口**。
- 代码中只有一个推荐默认值 `config.DEFAULT_PORT = 18765`（**已核实可用**，见下）。

## 原三条待定的定稿答案

1. **`18765` 冲突核查：可用。** 本机 Joker 实测无进程监听 18765，`/etc/services` 无此条目，
   也不在 FNOS 自用端口（22/80/443/111/139/445/5666/5667/6099/3702/5355）与产品保留清单内。
   结论：定为默认推荐值；最终仍以启动时 bind 结果为准，占用即报错让用户改。
2. **FNOS 入口如何反代：不是按 manifest 固定端口，而是按包内 `app/ui/config` 的入口定义。**
   实测该文件支持两种端口无关/可变量机制：
   - `"port": "${port}"` 这类变量占位（已装应用 `wb2api`、`maibot`、`Agent2API` 均如此，manifest 无 `service_port`、`checkport=false`）；
   - `gatewaySocket` + `gatewayPrefix`（`meowtv`、`dianciniu`）：FNOS nginx `location /app/` →
     `unix:/var/run/trim_http_cgi.socket`，**按路径**转发到应用 socket，入口与端口完全无关。
3. **用户改端口后入口是否仍可用：取决于用哪种入口，已给出定稿与回退。**
   - `entry_mode = "socket"`（默认，首选）：入口走 socket 网关，**与端口解耦**，用户随便改端口都不影响入口，
     远程（FN Connect）也走同源路径 → 面板**可写端口**（`port_editable=true`）。
   - `entry_mode = "port"`（回退）：入口用 `"port": "${port}"` 跟随应用中心配置值；此模式下面板写端口会与平台存值漂移，
     因此 **`port_editable=false`**，改端口只在「应用中心 → 应用 → 配置 → 端口」。
   - 何时回退：阶段 5 实测 socket 网关不通（socket 路径/权限/协议平台未文档化）则切 `entry_mode="port"`，
     只改 `settings.json`，不改代码；同时把「远程入口依赖平台端口映射」列为终版风险交用户拍板，
     **不得改绑 `0.0.0.0`、不得开公网端口**。

## 前端需要改的两点（其余实现不变）

1. `/api/config` 新增 `panel.port_editable`、`panel.port_source`、`panel.entry_mode`、`panel.port_error`、`panel.running_port`；
   **设置页按 `port_editable` 决定**显示「端口输入框 + 保存」还是「只读值 + 改端口指引」，不要硬编码可写。
   `PUT /api/config/panel` 在只读模式下返回 `403 port_read_only`。
2. `needs_restart` 由**服务端**维护（= `port != running_port`），前端不要用「保存值 vs 运行值」自行推断。

## 用户操作路径（写进面板文案）

- 可写模式：设置页改端口 → 保存 → 「需要重启服务才生效：FNOS 应用中心 → 火影日常小助手 → 停止 → 启动」；
  保存时端口被占用 → 「端口 X 被占用，请换一个；不会自动改端口」。
- 只读模式：面板显示当前端口 → 「改端口：FNOS 应用中心 → 火影日常小助手 → 配置 → 端口」；
  若该端口被占用，应用不覆盖旧配置，写 `logs/port-error.log`，面板显示 `port_error=E_PORT_IN_USE` 与提示。
