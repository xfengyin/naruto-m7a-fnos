# CI 门禁与负控清单（测试工程师，2026-12-16 11:20）

适用仓库：`xfengyin/naruto-m7a-fnos`（tier-github）。本文是**门禁审计结论 + 缺口 + 归属**，
不是愿望清单：每条都写明「现在会不会真的红」「谁来做」「加在哪一步」。

原则：**一个永远通过的检查和一个干净仓库的输出完全一样**，所以每条门禁都必须配一条
能把坏输入塞进去、并断言它会红的负控。本仓库已在 `Panel Static Check` 里做了示范
（`ci.yml` L87–L99 的 planted html probe），本文把同一做法推广到其余安全语义。

## 1. 现有 CI 门禁审计（`.github/workflows/ci.yml`）

| # | 门禁 | 现状 | 判定 | 说明 |
|---|---|---|---|---|
| 1 | `Lint`（ruff format / ruff check / mypy） | 有 | **必须保留** | 详见 G9：`mypy` 无参可能静默漏目录 |
| 2 | `Test (Python 3.11)` | 有 | **必须保留** | `requires-python >=3.11`，下界必须真跑 |
| 3 | `Test (Python 3.12)` | 有 | **必须保留** | FPK 内置解释器版本 |
| 4 | `Panel Static Check` + 植入探针负控 | 有 | **必须保留** | 全套唯一带负控的门禁，是范本 |
| 5 | `CI Summary`（`needs: lint,test,panel-static`） | 有 | **必须保留** | 分支保护的必需检查就是它 |
| 6 | 敏感物/端口字面量扫描 | **无** | **必须新增** | 本次已交付脚本，见 §3 G2 |
| 7 | 覆盖率门槛 | **无** | **必须新增** | 见 G1 |
| 8 | 安全扫描（bandit / pip-audit） | **无** | 建议新增 | 见 G3 |
| 9 | 前端端口单测（`node --test panel/dev/ports_test.mjs`） | **无（只在本地跑过）** | **必须新增** | 现场验证 8/8 通过，但 CI 不跑就等于没有 |
| 10 | FPK manifest/打包静态校验 | **无** | **必须新增** | 已发现真实冲突，见 G5 |

实测（本机只读运行）：

```
$ python3 scripts/check_panel_static.py
PANEL-ASSETS: 7
PANEL-PASS: 7 个文件通过            # exit=0

$ node --test panel/dev/ports_test.mjs
ℹ tests 8 / pass 8 / fail 0          # exit=0
```

## 2. 我认为属于「假绿」的现有断言（要么改，要么补负控）

| # | 假绿点 | 为什么危险 | 处置 |
|---|---|---|---|
| F1 | `check_panel_static.py` 在 `panel/` 为空时打印 `PANEL-ASSETS: 0` 并 **exit 0**（L73–75） | #12 已落地 7 个资产；若有人误删整个 `panel/`（或改名），门禁照样绿 | 改为：`panel/` 目录存在但资产数为 0 → **失败**；目录整体缺失也失败。归属：前端开发改脚本（或我在测试 PR 里改） |
| F2 | 静态检查器只有 1 条规则（`主机:端口`） | `const PORT = 8090;` 这种裸字面量会漏（见 §3 NC-S3 实测） | 已由 `scripts/gate_negative_controls.py` 的 `scan_panel_assets` 兜住；建议后续收编进检查器，**只留一个入口** |
| F3 | `tests/test_panel_assets.py::test_no_hardcoded_port_or_origin` 只禁 3 个字面量（8090/18765/18766） | 写死 8080、3000、9000 等不在禁令内，pytest 仍绿 | 改为调用共享的 `PORT_DANGEROUS`/`PORT_ASSIGN`/`PORT_HOST_PORT` 规则（或直接 `from scripts...` 复用） |
| F4 | `test_dom_ids_used_by_app_exist_in_index` 只扫 `app.js` | `ports.js`、未来新增的 `*.js` 里的 `$("id")` 不受检 | 改为遍历 `panel/assets/*.js` |
| F5 | `test_no_innerhtml_with_data` 只查 `app.js` | 新文件用 `innerHTML` 不会被拦 | 同上，遍历全部 JS |
| F6 | `test_no_client_side_secret_storage` 只禁 3 个 API | `indexedDB`、`caches`、`navigator.credentials` 不在禁令内 | 补全名单；并加「`api.js` 的 fetch 不得带 `credentials:"include"` 到非同源」类断言（阶段 3 有服务端后再补） |
| F7 | `CI Summary` 的 `needs` 白名单硬编码 3 个 job | 以后加 `security`/`e2e` 若忘了加进 summary，**PR 会以旧 summary 通过** | summary 里加断言：`needs` 列表数量与 `ci.yml` 中 job 数一致；或改用矩阵聚合 |
| F8 | `ports_test.mjs` 的 CFG 是**手抄**的服务端保留端口清单 | 服务端清单变了、前端 fixture 不跟着变，测试仍绿（漂移） | 由服务端下发真实清单做断言，或 CI 里比对 `config.RESERVED_PORTS` 与 fixture（见 NC-P4 思路） |
| F9 | 端口单测覆盖了纯函数，但**没有任何一条**证明「端口被占用 → 409 且不落盘」 | 这是用户明确要求「不静默换端口」的核心语义，目前只有 mock 手工点过 | 服务端接口落地后由后端加集成测试 + 我加负控（NC-PT1） |

## 3. 负控清单（已实现可直接跑 / 待实现）

脚本：`scripts/gate_negative_controls.py`（**只用标准库**，不联网、不装工具链）。

```bash
python3 scripts/gate_negative_controls.py            # PR 门禁：可运行的负控必须全绿
python3 scripts/gate_negative_controls.py --strict   # 阶段 5 / 发版门禁：GAP、PENDING 一律失败
```

实测输出（2026-12-16 11:19）：

```
PASS  NC-S1 写死 http://127.0.0.1:8090 必须被检出
PASS  NC-S2 相对路径必须放行（防永远变红）
GAP   NC-S3 裸端口字面量必须被检出 :: check_panel_static.py 只匹配「主机:端口」；已由本脚本 scan_panel_assets 兜住
GAP   NC-S4 面板资产内出现 cookie/secret 实值必须被检出 :: 同上
PASS  NC-P1 保留端口 8080 被拒（抛的是 ConfigError，类型不对也算失败）
PASS  NC-P2 端口边界 1024/65535 接受、1023/65536 拒绝
PASS  NC-P3 DEFAULT_PORT(18765) 不在保留清单
PASS  NC-P4 契约文档 reserved_ports 与服务端一致 :: 17 个端口全部命中
PASS  NC-J1 前端 validatePort 拒保留端口/拒越界/收边界 :: 7 例
PASS  NC-J2 panel/dev/ports_test.mjs 8 项通过
PASS  NC-H1 敏感物扫描器能报出裸端口字面量（植入 8090）
PASS  NC-H2 敏感物扫描器能报出 cookie 实值（植入 naruto_session=...）
PASS  NC-H3 敏感物扫描器对干净样例放行（防永远报红）
PASS  NC-H4 仓库 panel/ 发布资产无端口字面量、无敏感物
PENDING NC-A1 / NC-Q1 / NC-PT1 / NC-M1 / NC-L1 / NC-SEC1（见下表）
== summary: pass=13 gap=2 pending=6 fail=0 ==
```

### 3.1 各安全语义的负控与归属

| NC | 安全语义（来自契约/AC） | 负控方式（怎么证明它真的会红） | 归属 | 何时必须就位 |
|---|---|---|---|---|
| NC-S1/S2/S3/S4 | 前端不写死端口、不出现 secret | 坏输入 → 检查器非零；好输入 → 必须放行 | 前端开发（S1/S2 已有）+ 我（S3/S4 已兜住） | 已就位 |
| NC-H1..H4 | 发布界面资产无端口字面量/敏感物 | 自证 3 条（报得出、放行干净）+ 扫真目录 | **我（已实现）** | 已就位，待接入 CI（G2） |
| NC-P1..P4 | 端口校验不静默放行、默认值不撞黑名单、文档与代码不漂移 | 直接对 `config.validate_port` 断言抛错类型 | 我（已实现） | 已就位 |
| NC-J1/J2 | 前端校验与后端规则一致 | node 直跑边界 + 保留端口 | 前端开发提供用例、我补 CI 接入 | 已就位，待接入 CI（G2） |
| **NC-A1** | 所有 `/api/*` 未认证 → 401 | 写一个 `assert_requires_auth(base)` helper：对真 app 必须过；对**故意不校验的 stub 服务（30 行 `http.server`）必须断言失败** → 证明 helper 不是空转 | 后端开发实现服务；**我**写 helper+stub | 面板服务落地后立即（阶段 3） |
| **NC-Q1** | `waiting_scan` 时 `POST /api/qr/refresh` → 409 `scan_pending` | 同上模式：stub 在 waiting_scan 返回 200，helper 必须报失败 | 后端开发 + 我 | 阶段 3（前端已按此实现，服务端必须同步，否则会作废用户正在确认的登录） |
| **NC-PT1** | 端口被占用 → 409 `port_in_use` 且**不落盘**；只读模式 → 403 `port_read_only` | 先占用一个端口再 PUT，断言 409 且 `settings.json` 字节未变；把 `entry_mode` 设为 `port` 断言 403 | 后端开发 + 我 | 阶段 3 |
| **NC-M1** | `initial_password.txt`/`auth.json` 安装后、升级后、启动后均 0600 | 预置 0700 → 调启动/回调 → 断言 0600 且**内容字节不变**（0.0.5 自测已有等价项 `secret_file_mode_hardened`，迁移时要保留） | 后端开发迁移 + 我 | 阶段 3（迁移 spike 代码时一并搬测试） |
| **NC-L1** | 日志/证据/备份不出现 cookie、token、二维码内容、账号 | 喂一段含 `naruto_session=<hex>` 的日志给脱敏扫描，断言判红；再喂干净日志断言放行 | **我** | 阶段 3–4 |
| **NC-SEC1** | 提交物不含 profile/cookie/二维码/`initial_password.txt`/真实账号 | PR 前扫 diff（复用 `scan_panel_assets` 的正则 + `git ls-files` 白名单） | Gitea 管家 + 我提供正则 | 立即（面板 PR 合并前） |

模式说明（NC-A1/NC-Q1/NC-PT1 共用）：**不要**为了负控去改生产代码加 `if TEST_MUTANT`。
正确做法是把「检查什么」写成一个可复用的断言函数，然后对**真实现**和**故意写坏的 stub** 各跑一次：
对真实现通过、对 stub 必须失败。这样负控本身也被验证了，且生产代码零污染。

## 4. 需要加进 CI 的改动（建议，归属与位置）

```yaml
# 位置：.github/workflows/ci.yml
# 1) 归属 Gitea 管家：给 test job 加覆盖率门槛（G1）
      - name: Run tests
        run: python -m pytest -v --cov=src/naruto_fnos --cov-report=term-missing --cov-fail-under=60

# 2) 归属 Gitea 管家：新增 job，前端端口单测（G2/门禁 9）
  panel-js:
    name: Panel JS Tests
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with: { node-version: "22" }
      - run: node --test panel/dev/ports_test.mjs

# 3) 归属 测试工程师(脚本已交付) + Gitea 管家(接线)：门禁负控与敏感物扫描
  gates:
    name: Gate Negative Controls
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.12" }
      - run: python scripts/gate_negative_controls.py

# 4) 归属 Gitea 管家：security job（G3）
  security:
    name: Security Scan
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.12" }
      - run: pip install bandit pip-audit
      - run: bandit -q -r src scripts
      - run: pip-audit -r requirements-dev.txt
```

注意：`CI Summary` 的 `needs` 必须同步加上 `panel-js`、`gates`、`security`（F7），
否则分支保护看的是旧 summary，新 job 红了也合得进去。

## 5. 审计中发现的**真实缺陷**（阶段 2 内必须改）

| # | 问题 | 证据 | 影响 | 归属 |
|---|---|---|---|---|
| **D-M1** | `packaging/fpk/manifest` 仍写 `service_port = 18765`、`checkport = true`，与架构师 11:15 定稿（入口走 `app/ui/config`（socket 网关或 `${port}` 变量），**manifest 不写 `service_port`、`checkport=false`**）直接冲突 | `packaging/fpk/manifest` L16–L19；`docs/port-config.md` L22「已装应用 manifest 无 service_port、checkport=false」 | 若端口可改而 manifest 写死 18765，平台会按 18765 探活/映射 → 用户改端口后入口失效或应用被判「端口异常」；这正是用户改向要避免的坑 | 后端开发（随 FPK 外壳任务改）+ 我复核 |
| **D-M2** | 没有门禁盯 manifest 与 `config.DEFAULT_PORT`/`port-config.md` 的一致性 | 同上 | 同类漂移会再次发生 | 我新增 `NC-MANIFEST1`（阶段 3 随外壳落地） |
| **D-M3** | `panel/` 为空即绿（F1） | `check_panel_static.py` L73–75 | 面板被误删/改名，CI 仍绿 | 前端开发改脚本 |
| **D-M4** | CI 不跑前端端口单测、不跑敏感物扫描 | §4 | 安全语义只靠本地手点 | Gitea 管家接线（脚本已交付） |

## 6. 结论：阶段 2 能否算完成

- **可以算完成的是**：端口方案与接口契约定稿（`docs/port-config.md`、`docs/api-contract.md`）、
  仓库与 CI 骨架、面板六页初版、后端骨架与配置层。这些有可复核产物。
- **不能算完成的 4 条**（都在阶段 2 范围内、成本很低，建议立刻补）：
  1. **D-M1** manifest 与端口定稿冲突（后端开发，15 分钟）；
  2. **G2/门禁 9** 把 `gate_negative_controls.py` 与 `node --test` 接进 CI（Gitea 管家，10 分钟）；
  3. **F1** 面板 0 资产不得算绿（前端开发，5 分钟）；
  4. **G1** 覆盖率门槛（Gitea 管家，5 分钟；`--cov-fail-under` 起步可设 60 再随实现上调）。
- 其余 GAP/PENDING 按 §3.1 的归属与时机推进；**阶段 5 发版门禁必须用 `--strict`**，
  届时 `PENDING=0` 才算把安全语义补齐。

维护约定：新增任何「必须永远为真」的约束时，同时提一条负控写进本文 §3.1；
没有负控的门禁视为不可信，评审时按未完成处理。

## 基线演进与 `--strict`

| 时间 | 状态 | 说明 |
|---|---|---|
| 2026-12-16 12:0x | `pass=11 fail=0`（非 strict） | 起点，NC-P4 因 main 的 `RESERVED_PORTS` 缺 3 个端口而红 |
| 2026-12-16 12:1x | `pass=23 gap=0 pending=0 fail=0` | #6 合入后 pending 清零、空值反代头缺陷修复；**切 `--strict`** |
| 2026-12-16 12:4x | `pass=25 gap=0 pending=0 todo=0 fail=0` | #11 落地 `click_anchor()` 后 `NC-ANCHOR` 从 TODO 转为真检查；新增 `NC-FLAGS`。CI 基线门槛同步提到 **25** |

切换 `--strict` 的判据（不要放宽）：`pending=0 && todo=0 && fail=0`。`--strict` 要求 `GAP/PENDING`
也为 0，用来防止「功能被删掉后又悄悄退回 PENDING」造成假绿。

`NC-ANCHOR` 的两处口径修正（2026-12-16，管家在接入时发现）：
1. 它原先按**假设接口** `click_anchor(dict, click=..., log_sink=...)` 编写，与真实
   `click_anchor(registry, anchor_id, driver, *, content_rect, audit_path)` 不符，会抛
   `TypeError`。已改为真实 API，三段（负例/正控/反例）判据不变；
2. 正控必须走唯一合法路径 `set_prep()` → `mark_verified(stage="stage5", evidence=...)`——
   阶段 2/3 直接 `register(verified=True)` 是被禁止的，不要为了跑通去改 `verified`。

`NC-FLAGS` 的扫描口径修正：改为 **AST 扫描字符串常量并跳过 docstring**。原先按行子串扫描，
把 `driver/flags.py` 模块文档里那句「不得使用 --disable-blink-features=AutomationControlled」
误判成违规——那是**防御性说明**，不是使用。

### 已知的「负控覆盖不到的」一条：启动顺序

`app.build_app()` 的既定顺序是 **先装配面板上下文、再尽力启动驱动**：驱动工厂抛错或
`launch()` 失败只写 `driver_status`/`driver_reason`，面板照常监听。这条**由 pytest 覆盖**，
不是负控：

`tests/test_app_wiring.py::test_driver_factory_failure_keeps_panel_reachable` 断言
驱动工厂抛错时 `/api/status` 仍 200、`/api/live` 409、selfcheck 的 `driver.reason` 含
`factory_failed`。

**负控脚本不覆盖这条**（实测：把 `app.py` 改成「驱动先起且异常不外捕」后，
`gate_negative_controls.py --strict` 仍是 `pass=25 fail=0`，只有 pytest 那条会红）。
负控是「证明检查会红」的元检查，不负责业务顺序；这类装配顺序断言留在 pytest 里。
若要给负控补一条，需要的是「篡改后断言必须红」的形态，属于阶段 3 之后的增强，不在当前基线内。

### 两次「负控第一次撞真实实现」的口径修正（小结）

| 项 | 原写法 | 问题 | 修正 |
|---|---|---|---|
| `NC-FLAGS` | 按行子串扫描 `src/` | 把 `driver/flags.py` 文档里「**不得**使用 …AutomationControlled」的防御性说明判成违规 | 改 **AST 扫描字符串常量并跳过 docstring** |
| `NC-ANCHOR` | 假设接口 `click_anchor(dict, click=…, log_sink=…)` | 与真实 API 不符，实测 `TypeError` | 改真实 API `click_anchor(registry, anchor_id, driver, *, content_rect, audit_path)`；**正控走唯一合法路径** `set_prep()` → `mark_verified(stage="stage5", evidence=…)` |

结论：**负控写在前、实现在后，第一次撞真实实现必然有摩擦**——这属于正常迭代，
处理原则是「先验证红线/真实现本身对不对，再改负控」，绝不靠放宽判据让门禁变绿。
