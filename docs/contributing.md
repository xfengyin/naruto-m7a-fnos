# 贡献与协作约定

本仓真相源是 GitHub（tier-github），CI 在 GitHub Actions 跑，构建与测试**只在 CI**。

## 分支与 PR

- **每任务一分支一 PR**，不直推 `main`。`main` 已开分支保护：要求走 PR、必需检查 `CI Summary`。
- PR 必须 **CI 全绿**（至少 `CI Summary`）才合并。
- 不擅自发版、打 tag；发版与公开推送需用户确认。
- 未合并前不要 force-push 别人的分支；自己的分支也尽量追加提交而非重写历史。

## 一任务一 worktree（多人同机协作的硬要求）

多人在**同一台机器**上协作时，最容易出的事故是「共享工作区里 `git add -A` 把别人的半成品扫进自己的提交」。本仓已真实发生过一次：面板分支的两笔提交混入了后端与架构师的改动（非面板内容共 21 个文件，虽与 main 逐文件一致、无冲突，但 review 无法聚焦，最终只能重建分支）。

因此：

1. **一人一任务一 worktree 一分支**：
   ```bash
   cd <主工作区>            # /vol1/work/naruto-m7a-fnos
   git fetch <remote> main
   git worktree add /vol1/work/naruto-<任务> -b feat/<任务> FETCH_HEAD
   cd /vol1/work/naruto-<任务>   # 你的活全在这里干
   ```
   用完 `git worktree remove /vol1/work/naruto-<任务>` 收尾（分支保留）。
2. **禁止 `git add -A` / `git add .`**。只 `git add` 自己负责的路径，提交前 `git status --short` 逐行确认没有别人的文件。
3. 主工作区 `/vol1/work/naruto-m7a-fnos` 只作为公共参考与集成点，**不作为提交台**。

## 代提交（替别人入库）

需要替他人提交时，必须做到三条，缺一不可：

1. **哈希稳定性校验**：对将要提交的路径算一次 `sha256sum` 汇总，**≥20 秒**后再算一次，两次一致才提交（证明作者已停笔，不会把写到一半的文件推上去）。
   ```bash
   P="panel tests/test_panel_assets.py"
   h1=$(find $P -type f -not -path "*/__pycache__/*" -exec sha256sum {} + | sort | sha256sum)
   sleep 22
   h2=$(find $P -type f -not -path "*/__pycache__/*" -exec sha256sum {} + | sort | sha256sum)
   [ "$h1" = "$h2" ] || { echo "仍在写入，暂不提交"; exit 1; }
   ```
2. **只取该作者的文件**，其余一律不进 index；若其改动依赖他人尚未入库的模块，**整组留到一个 PR**，不要拆散模块与它的引用方。
3. **PR 描述里注明**「代 XXX 提交」，并写清快照时间、稳定性校验结果、取了哪些路径。

## 敏感物红线

提交前必须扫过，任何一项命中即不得合入：

- 文件名：`profile/`、`cookies*`、`*qr*`、`initial_password.txt`、`auth.json`、`*.fpk`、`*.pem`、`*.key`；
- 内容：私钥块、`password=`/`cookie=` 实值、`Authorization: Bearer/Basic`、内网地址（`192.168.*`、`10.*`）、真实账号；
- 前端不得在浏览器侧存会话（无 `localStorage` / `document.cookie` 写入），`tests/test_panel_assets.py` 会拦截。

`panel/dev/*` 是本地 mock 与单测，**不进发布产物**；`scripts/check_panel_static.py` 对 `dev/` 显式豁免并打印 `PANEL-SKIP-ASSET`，不是静默跳过。

## 门禁与「假绿」

- CI 门禁清单与归属见 [`docs/test-gates.md`](test-gates.md)。
- 任何检查都必须有**负控**：证明它对「故意写坏的输入」会红。`scripts/gate_negative_controls.py` 就是这个自证的集合，CI 会跑它并断言 `fail=0` 且 `pass` 数不低于基线。
- 新增 CI job 时，**必须同时**加进 `summary` 的 `needs` 与判定逻辑，否则它红了也挡不住合并。
- 覆盖率阈值 `--cov-fail-under=75`（实测 75.19% 向下取整），**只能升不能降**；降阈值需在 PR 里写明理由与数据。

## 取证纪律（阶段 5 实机验收）

- 用户漏做某一步造成的证据缺口，**不得事后补造缺失的 run 目录**；只能在后续 run 里用字段交叉印证，并由测试工程师裁决；证明不了就从干净起点重做。
- `config_callback` 没有实机触发记录时只能记 BLOCKED，不得默认 PASS。
- 证据只记域名、数量、存在性；不落二维码、token、cookie 值、账号密码。profile 与原始敏感帧放 `0700` 私有目录。
- 采集规范见 [`docs/stage5-acceptance-spec.md`](stage5-acceptance-spec.md)。

## 批量改写脚本的硬红线（2026-12-16 事故后补）

- **禁止对 `evidence/` 等取证目录执行任何批量改写脚本**（正则替换、格式化、编码转换都不行）。
  取证目录只允许「新增文件」与「人工逐处编辑」，因为那里的每一行都是复核凭据，丢了无法重建。
- 批量改写必须先：`cp` 备份到临时目录 → **干跑**并打印将命中的行 → 人工确认 → 再落盘。
- 判据只允许**精确匹配已知模式**（如占位符字面量），不允许「同一 token 出现两次」这类经验规则 ——
  合法的重复标识、成对的 `package=`/`source=` 哈希、重复的版本号都会被误伤。
- 误改已经发生时：立即停用脚本、逐文件核对、能按原记录逐字复原的复原并给出新旧 sha256 对照，
  复原不了的**保留 `LOST-LINE` 标记并写修正说明**，**绝不凭记忆把内容补成「原文」**。
