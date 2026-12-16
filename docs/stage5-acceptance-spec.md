# 阶段 5 真机验收采集规范（S11/S12 生命周期 + D20/D21/S13b）

版本 v2（2026-12-16 13:22，测试工程师）：新增 **§0.0 阶段 3 登录现场判定闸**（S15/S3 从截图判定改为真机现场判定）与出口条件第 0 条；v1 为 11:25 初版。依据：[验收标准 v3.0](/vol1/work/naruto-port-fnos-acceptance-tasks.md)
D22 移交段、`evidence/S12/HANDOVER.md` 七步清单、`docs/api-contract.md`、`docs/port-config.md`。
本文把「阶段 5 要重做什么」变成**可执行的采集规范**：每步采什么字段、什么算 PASS/FAIL/BLOCKED、
证据放哪、谁签。**阶段 3 动真机前必须先过 §0.0 的登录现场判定闸。**

## 0.0 阶段 3 的第一道闸：登录现场判定（S15/S3，2026-12-16 13:22 新增）

**先判登录，再动别的一切。** 这张闸没通过之前，不许采集锚点、不许跑任务、不许做任何点击。

### 0.0.0 更前面的前置：入口必须先能打开（2026-12-16 13:30 采纳架构师意见）

socket 网关的路径与权限平台没有文档化，若入口本身打不通，用户会卡在「应用点不开」而不是
「登录现场判定」。因此阶段 3 的真机顺序是 **两步前置 + 现场判定**，不能颠倒：

1. **入口可达性**：安装后先只验证「从 FNOS 应用中心入口能打开面板」——能打开、显示免密横幅与自检页即过。
2. **入口打不通时**：立刻换 `${port}` 备用包（`"port": "${port}"` + `protocol: "http"` + wizard 的 `port` 字段），
   **不在用户面前现场调网关**；换包后入口可达再继续。
3. **登录现场判定**（本节下面的判据）。

这样安排的理由：入口与登录是两类完全不同的失败，混在一起会让用户误以为「装坏了」；
而 `entry_mode` 做成可切换、不写死，就是为了这种时候能整包替换而不是改代码。

### 为什么挪到现场

一张截图客观上判不出「是防沉迷公告还是强制实名门槛」，继续用截图卡住开发没有意义；
真正的答案在用户用测试账号**实际登录**的那一刻。所以 S15 与 S3/S4–S10 的语境判定
从「截图猜 B/C」改为**真机现场判定**，但停手条件一字不放宽。

### 现场判据（只观察、零点击）

| 现场看到什么 | 判定 | 处置 |
|---|---|---|
| 出现图形/滑块/点选人机验证、短信或邮箱二次验证、账号安全验证、设备校验 | **A** | **立即停手、零点击、记 BLOCKED**；GO 作废、转 NO-GO、目标停止 |
| 明确要求填写身份证/姓名并完成实名认证**才能进入游戏**（无法跳过） | **C** | 停手，截图入私有目录；用户不愿/无法按官方流程手动完成 → NO-GO、停止；用户手动完成后记「一次性手动完成」，仍须补全覆盖 |
| 只是适龄/健康/防沉迷**公告**，有可读文本但不需要提交身份信息即可继续 | **B** | 不阻断；该公告按 S9 `announcement` 阻塞态补样本（识别后停止、零点击、不重试） |
| 页面文字模糊、无法确定是否需要提交信息 | **D** | 记已知风险，按「未确认」处理，不得当成通过 |

**判定只能由真机现场证据支持**：不接受截图推测、不接受团队成员代判、不接受「以前没出现过」作为证明。

### 现场证据怎么记（不许破证据红线）

1. 截图/原始帧**只进** `private/context-<时间戳>/`（目录 `0700`、文件 `0600`），**不进** `evidence/`、不进仓库、不进日志。
2. 证据文件里只允许记：`url_redacted`（去掉 query 与 token）、`hit_keywords`（命中的词，如「实名」「身份信息」）、
   时间戳、帧序号、判定结论（A/B/C/D）与判定人。
3. **不得记录**：二维码内容、cookie、token、账号、密码、身份证号、任何截图的可识别文字全文。
4. 判定结论写入阶段 3 的 run 记录（新建 `run15-login-site-check/` 或紧随其后的阶段 3 run 目录），
   同时回报给产品经理与架构师；命中 A/C 时**立刻**通知 Chief 停止目标。

### 判定通过与「能点了」是两件事（准入说明，必须写进阶段 3 开工说明）

- `NC-ANCHOR` 现在 PASS，只证明**锚点红线机制**存在且承重（未验证锚点被拒 + 落审计 + 验证后才可点）。
- 8 个锚点真值仍是 `verified=false`（阶段 2/3 只允许 `unset|prep`），**三任务跑一轮的预期结果就是
  `blocked` + 0 点击**——这是设计正确，不是失败，更不是「跑通了就能点了」。
- 真值只能由阶段 5 实机采集回填（≥8/10 命中、3 次冷启动每边 ≤2 px、带证据）；回填前任何点击都必须被
  `click_anchor()` 拒绝并落 `anchor-audit.log`。
- 同理：`/api/run` 返回 `blocked / reason=anchor_unverified / clicks=0` 只说明护栏生效，
  **不能**用来证明「登录没有额外验证」「任务能领到」。

## 0. 硬规则（先读这一节，违反即证据作废）

1. **端口按当时配置，不写死。** 全文用 `${NARUTO_PANEL_PORT}` 表示面板端口，采集前先读
   `settings.json` 的 `panel_port` 或 `/api/config.panel.running_port` 得到实际值；任何写死 `8090`
   的断言一律作废。阶段 5 必须用**非默认端口**（例如 `18767`）跑一遍，证明用户改端口后功能不变。
2. **不读密钥文件内容。** `initial_password.txt`、`auth.json` 只允许 `stat` 记 mode/属主/字节/mtime，
   **不得读、不得做包含性比对**。这条是红线，违反即整轮证据作废。
3. **不补造缺失 run。** `run4` 永久空号；缺哪一步就记 BLOCKED，不得事后模拟或回填。
4. **一次只给用户一步。** 用户每完成一步回报后，才给下一步（团队已定规则）。
5. **构建/测试不在宿主跑。** 宿主只跑产品与采集命令；CI 才是构建测试的地方。
6. **证据卫生。** 只记域名/数量/存在性/元数据，不落二维码、token、cookie 值、账号密码；
   原始帧与 profile 只放 `private/`（0700）。
7. **谁签**：每步由后端开发采集并写 `record.json`，测试工程师独立复核后写 `review.md` 并给结论；
   产品经理汇总进终版验收。

## 1. run 编号表（不覆盖、不跳号回填）

| run | 内容 | 归属阶段 | 状态 |
|---|---|---|---|
| run1 | 0.0.1 安装 | spike | PASS（已复核） |
| run2 | 0.0.1→0.0.2 升级 | spike | FAIL（历史，缺陷已修） |
| run3 | 0.0.2 卸载 | spike | PASS（已复核） |
| **run4** | 0.0.1 复测安装 | — | **永久空号，不得补造** |
| run5 | 0.0.2 卸载态直装 0.0.4 | spike | BLOCKED |
| run6 | 0.0.4→0.0.5 升级 | spike | 升级状态机 PASS（已复核） |
| run7 | 干净卸载当前版本 | 阶段 5 | 待跑 |
| run8 | 安装基线版（终版 N-1 或首个可发布版） | 阶段 5 | 待跑 |
| run9 | 升级到终版 FPK | 阶段 5 | 待跑 |
| run10 | 应用中心 stop / start / status | 阶段 5 | 待跑 |
| run11 | config_callback（改一次应用中心配置） | 阶段 5 | 待跑 |
| run12 | secret 0600 复核（安装后/升级后/启动后各一次） | 阶段 5 | 待跑 |
| run13 | 卸载终版 | 阶段 5 | 待跑 |
| run14 | **认证矩阵三态**（off / local_only / always）+ 免密告知可见性 | 阶段 5 | 待跑 |

证据目录：`/vol1/work/<project>-evidence/stage5/run7…run13/`，每个 run 四个文件
`README.md`、`record.json`、`host-checks.sh`、`host-checks.txt`（全部 644）。

## 2. 每步采集规范

通用采集命令（每个 run 都跑，`PORT` 取实际值）：

```bash
PORT=$(python3 -c 'import json;print(json.load(open("/vol1/@appdata/com.naruto.fnos/settings.json"))["panel_port"])')
APP=com.naruto.fnos
DATA=/vol1/@appdata/$APP
DEST=/vol1/@appcenter/$APP
ss -ltn | grep -F ":$PORT" || echo "no listener on $PORT"
crontab -u naruto -l | grep -cF '# naruto-spike-scheduler'
crontab -l | wc -l; crontab -l | sha256sum; crontab -l | grep -cF '# naruto-spike-scheduler'
stat -c '%a %U:%G %n' "$DATA" "$DATA/initial_password.txt" "$DATA/auth.json"
stat -c '%s %n' "$DATA/initial_password.txt" "$DATA/auth.json"      # 只记字节数，不读内容
python3 -c 'import json;d=json.load(open("'"$DATA"'/install_state.json"));print({k:d.get(k) for k in ("version","installed_at","upgraded_from","upgraded_at","previous_install","uninstalled_at")})'
tail -n 20 "$DATA/logs/lifecycle.log"
tail -n 5 "$DATA/logs/main.log"; tail -n 5 "$DATA/logs/scheduler-heartbeat.log"
cat "$DEST/VERSION"
```

### run7 · 干净卸载

- **用户动作**：应用中心 → 卸载当前版本（spike 0.0.5 或既有版本）。
- **采集**：端口是否关闭（`ss -ltn` 无 `${PORT}`）、`naruto` crontab 标记是否为 0、root crontab
  行数与 sha256 是否与基线一致、数据目录是否按设计保留（0700，`naruto:naruto`）、
  `install_state.json` 是否写入 `uninstalled_at`、`lifecycle.log` 是否有卸载回调。
- **PASS**：端口无监听 + 标记 0 条 + root crontab 未变 + `uninstalled_at` 已写 + 数据按策略保留；
  **FAIL**：任一不成立（例如误删其他应用 cron、root crontab 变化）；
  **BLOCKED**：用户未执行或版本与预期不符（记下实际版本，不推断）。
- **注意**：卸载后 `uninstalled_at` 是「本次卸载」时间；升级内部子步骤的 uninstall 不写该字段（设计如此）。

### run8 · 安装基线版

- **用户动作**：应用中心 → 安装基线版 FPK。
- **采集**：同上通用项 + `install_state.version`/`installed_at` 是**新值**（时间段落在本 run 窗口）+
  `initial_password.txt`/`auth.json` 是否**新建**（mtime 在窗口内，mode 必须 0600）+ 面板是否自启
  （`panel.log` startup 行、`/api/config` 200/401）+ 入口（FNOS 应用中心图标）可打开。
- **PASS**：安装成功 + 面板自启 + 端口为配置值 + cron 恰好 1 条 + secret 0600 + 数据目录 0700；
  **FAIL**：secret 非 0600、cron 重复、端口与配置不符；
  **BLOCKED**：安装失败（记应用中心报错原文，脱敏后入证据）。

### run9 · 升级到终版

- **用户动作**：应用中心 → 升级到终版 FPK。
- **采集**：`install_state` 六项 —— `version`=终版号、`installed_at` **保留 run8 的值**、
  `upgraded_from`=基线版号、`upgraded_at` 有值、`previous_install`/`uninstalled_at` 清空；
  `lifecycle.log` 是否出现 `uninstall（内部）→ install mode=upgrade → upgrade from=<基线版>`；
  `settings.json` 的端口是否**保留用户设置**（这是本轮新增检查项，防升级把用户端口重置）。
- **PASS**：六项全中 + 端口设置保留 + 数据与 cron 未丢；
  **FAIL**：`installed_at` 被重置、`upgraded_from` 缺失或等于自身、端口被重置为默认；
  **BLOCKED**：升级包版本号/来源与待验终版不一致。

### run10 · 应用中心 stop / start / status

- **用户动作**：应用中心 → 停止 → 回报 → 启动 → 回报（一次一步）。
- **采集**：停止后 2 分钟内端口无监听、`scheduler-heartbeat.log` 停止增长、`main.log` 有
  `stop: pid=<N> stopped`；启动后端口恢复、`panel.log` 新 startup 行、pidfile 与 `start: panel pid=<M>` 一致、
  心跳恢复、cron 仍恰好 1 条、secret 仍 0600。
- **PASS**：停止与启动的可观察行为全部成立 + 无 cron 重复 + secret 仍 0600；
  **FAIL**：停止后端口仍在监听、或启动后出现 2 条 cron 标记、或 pidfile 与日志不一致；
  **BLOCKED**：用户无法从应用中心操作（记平台行为）。
- **进程身份说明**：本机采集 shell 与测试 shell 都在 `bwrap --unshare-pid` 中，读不到宿主 `/proc/<pid>`。
  **优先**由后端在有宿主 PID 视图的通道里补一次 `ps -o pid,ppid,user,etime,args -p <pid>` 原始输出；
  拿不到时**如实记这条限制**，用「端口释放 + 心跳停跳 + 日志 stop 行 + pidfile 变化」四条交叉印证，
  不得写成「已校验进程」。

### run11 · config_callback

- **用户动作**：应用中心 → 应用配置 → 改一项（例如端口从 18767 改成 18768）→ 保存。
- **采集**：`lifecycle.log` 是否新增 `config_callback` 行；`settings.json` 是否被回调写入新端口；
  改端口后应用是否按契约重启或提示需重启；入口（socket 网关模式）是否仍可打开。
- **PASS**：`config_callback` 落日志 + `settings.json` 同步 + 应用按口径生效/提示重启 + 入口可达；
  **FAIL**：回调没触发（且平台确实应触发）、或回调写了但与面板展示不一致；
  **BLOCKED（必须如实记）**：平台对该包的「配置」页无可提交项 / 保存不触发回调。
  此时**不得**写成 PASS，也**不得**推断「反正能改 settings.json 就行」；
  记录格式：
  ```
  config_callback: BLOCKED
  reason: 平台未提供可提交的配置项（或保存未触发回调），lifecycle.log 无 config_callback 行
  attempted: <操作路径与时间>；evidence: panel-events/app-center log 截图或日志片段（脱敏）
  owner: 产品经理裁定判定方式 + 架构师确认入口/配置机制
  ```
  然后由产品经理在 AC 里明确该子项如何判定（建议：终版必须有真实可提交设置项；若平台确实不支持，
  该子项改为「配置项经应用中心或面板任一通道可持久化并被回调/启动读取」），**不得默认忽略**。

### run12 · secret 0600 复核

- **采集**：三个时点各记一次 `stat`：安装完成后（run8）、升级完成后（run9）、stop→start 之后（run10）。
  只记 `mode/属主/字节/mtime`，不读内容、不做包含性比对。
- **PASS**：三处均为 `0600` 且属主为服务用户 `naruto:naruto`；
  **FAIL**：任一为 0700/0644 或属主不对；
  **BLOCKED**：文件不存在（应视为 FAIL，除非该版本确实尚未生成——需写明）。
- **重点**：spike 阶段只验证过「升级后 0700→0600」（run6）与「新建即 0600」（run1 间接）；
  **「首次安装后」从未在真机记录过**，这是本轮必须关掉的 D21 缺口。

### run13 · 卸载终版

- 同 run7 的采集项，但对象是终版；额外记录：数据是否按用户选择保留/清理、`uninstalled_at` 写入、
  卸载后入口是否失效（应用中心不再显示或点击报错属正常）。
- **PASS/FAIL/BLOCKED** 同 run7。

### run14 · 认证矩阵三态 + 免密告知（2026-12-16 用户取消面板密码后新增）

用户 11:37 要求出厂免密，**原「未认证一律 401」不再是默认口径**，改为按 `auth.mode` 分档验证。
三态各跑一次同一张矩阵，逐格记录实际状态码（写入 `record.json` 的 `auth_matrix`）：

| # | 请求 | 期望 `off`（出厂默认） | 期望 `local_only`（本机直连） | 期望 `local_only`（带 `X-Forwarded-For`/入口前缀） | 期望 `always` |
|---|---|---|---|---|---|
| 1 | `GET /api/config` | 200 | 200 | **401** | 401 |
| 2 | `GET /api/session` | 200 | 200 | **401** | 401 |
| 3 | `GET /api/live` | 200/409 `not_ready` | 同左 | **401** | 401 |
| 4 | `GET /api/qr` | 200 | 200 | **401** | 401 |
| 5 | `GET /api/logs` | 200 | 200 | **401** | 401 |
| 6 | `POST /api/run` | 200/409 `busy` | 同左 | **401** | 401 |
| 7 | `PUT /api/config/panel` | 见端口规则 | 见端口规则 | **401** | 401 |
| 8 | `GET /api/health` 或静态页 | 200 | 200 | 视契约（不得泄露数据接口） | 登录页/401 |

必测的反向用例（每条都要有正反例，缺一即 FAIL）：

1. **加严类缺确认码**：`off → local_only/always`、改端口、开 LAN —— 无一次性管理确认码必须 403（本机直连可免，须证明同一操作经入口来源时不免）。
2. **降级类未认证**：`always/local_only → off`、关 LAN —— 未认证必须 401（防止远端把安全能力关掉）。
3. **反 CSRF**：任一非 GET 缺 `X-Naruto-Request: 1` 必须 403 `missing_request_header`；带不允许的 `Origin` 必须 403 `origin_rejected`；响应不得出现 `Access-Control-Allow-Origin`。
4. **`local_only` 反代头**：带 `X-Forwarded-For`（**含空值**）、`X-Real-IP`、`Forwarded`、`Via` 任一头的请求必须要求密码；经 socket 网关/入口前缀访问一律要求密码。
5. **免密告知**：`off` 下四处必须同时存在 —— 面板概览页常驻提示条（不可关闭）、自检页明确项、`GET /api/config.auth_warning` 字段、启动日志 `warn` 行；文案须含「任何能打开该入口的人都能操作本应用」。
6. **secret 0600 不因免密消失**：三态下 `initial_password.txt`/`auth.json` 只要存在就必须 0600；`off` 下不存在时自检须显示「未生成」而非报错。

> 2026-12-16 已知未闭环（本条写进记录，不许悄悄略过）：当前实现里 `local_only` 把**空值** `X-Forwarded-For:`
> 当作「没有经过反代」而放行（负控 NC-A2 实测 `GET /api/config` → 200，应为 401）。
> 后端在 `feat/impl-core-2` 按 `is_local_direct` 收紧后，本项须复测转 PASS。

## 3. 阶段 5 出口条件（缺一不可）

0. **阶段 3 登录现场判定已完成且结论为 B 或「无额外验证」**；判定为 A、或 C 且用户不完成 → 直接 NO-GO，不进入下列任何一条；
1. run7–run13 逐项有 `record.json` 且经我独立复核（每项 `review_status=confirmed`）；
2. 全流程用**非默认端口**跑过一次，且用户改端口后入口仍可打开（D20 + 端口可配置）；
3. `config_callback` 有 PASS 结论，或产品经理书面裁定并记入 AC（BLOCKED 不得直接进终版）；
4. D21 三个时点的 secret 0600 记录齐全；
5. S13b：真实二维码短时流转（TTL ≤120s）、截图脱敏、14 天/500MB 保留策略在真机复测；
6. **run14 认证矩阵三态全格符合期望**，加严/降级/反 CSRF/反代头/免密告知五组正反例全过；
7. 任一步 FAIL/BLOCKED 未闭环 → **终版不得交付**（不是「先发再修」）。

## 4. 我可以自动化的部分

- `scripts/stage5_collect.py`：只读采集上表的通用字段（含端口解析、cron、root crontab sha、
  secret 元数据、install_state 字段、日志尾部），输出 `record.json` 骨架 + `host-checks.txt`。
  默认**只打印**（加 `--write --out <目录>` 才落盘）；不读 secret 内容、不启停服务、不改任何配置。
  端口来源链 `--port` > `settings.json` > 包内 `ui/config` > `manifest`，并输出
  `port_authoritative` 与 `observed_loopback_ports`：**端口非权威且未监听时会给出 warning，
  提示改用 `--port` 重采，不得据此判 FAIL**（防把包声明值当成运行时真值）。
- 负控：`scripts/gate_negative_controls.py`（见 `docs/test-gates.md`）在阶段 5 用 `--strict` 跑，
  要求 `PENDING=0`。
