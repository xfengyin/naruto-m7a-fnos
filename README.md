# 火影日常小助手 · 飞牛 fnOS 版

《火影忍者》手游的**日常领取**小助手，以飞牛 fnOS **原生 FPK 应用**运行。
游戏通过腾讯 START 云游戏网页版进入，由无头 Chromium 负责画面与点击；
本机不装游戏客户端、不需要显卡。

> **当前状态：阶段 2「仓库骨架与 CI 门禁」。**
> 本仓目前只有配置层是可用实现，驱动 / 会话 / 任务 / 调度 / 外壳 / 面板均为占位。
> 尚未产出可安装的 FPK，也没有任何功能经过端到端验证。

## 定位与范围

只做三个纯领取任务，固定顺序执行：

1. 邮箱领奖
2. 活跃宝箱
3. 月签到 / 一乐拉面

**不做**：战斗、PVP、商店、交易、充值、抽卡、兑换码文本输入、多账号、自动登录。

其它既定约束：

- 单账号；**扫码登录由用户人工完成**，本程序不保存账号密码、验证码。
- 不绕过任何登录安全提示、人机验证或反自动化检测；一旦遇到即停止并记录。
- 面板**强制初始密码**，默认只绑 `127.0.0.1`，远程访问只经 FNOS 应用中心入口转发。
- 面板**端口由用户配置**（数据目录内 `settings.json`），推荐默认值避开常见软件端口；
  端口被占用时明确报错并提示修改，不静默换端口。
- 单任务 10 分钟、整轮 30 分钟上限；错过计划不补跑；日志保留 30 天、截图 14 天、合计 ≤ 500MB。

## 目录结构

```
src/naruto_fnos/
  config.py        配置层（当前唯一可用实现）：端口校验与持久化
  driver/          设备驱动抽象：launch / capture_frame / click / observe
  session/         两层会话：START 登录态、火影游戏层登录态
  task/            三个领取任务
  scheduler/       计划触发、单实例锁、超时与不补跑
  shell/           FPK 生命周期、面板进程、密钥文件权限（0600）
panel/             网页面板（占位）
packaging/fpk/     FPK 打包树：manifest、cmd 回调、config、wizard（占位）
scripts/           仓库自检脚本
tests/             单元测试
docs/              设计说明与待决事项
```

## 开发与 CI

```bash
python -m pip install -r requirements-dev.txt
ruff format --check src tests scripts
ruff check src tests scripts
mypy
python -m pytest -v
```

CI（GitHub Actions）跑 Lint、Test（3.11 / 3.12）、Panel Static Check，
汇总 job 为 `CI Summary`。**构建与测试只在 CI 跑**，不在 FNOS 宿主安装业务构建工具链。

FPK 打包用 `fnpack`，需要在 fnOS 环境执行，不在 CI 里做；详见 `packaging/README.md`。

## 面板认证（默认免密）

面板认证由数据目录 `settings.json` 的 `auth.mode` 控制，出厂默认 **`off`**：

| `auth.mode` | 行为 |
| --- | --- |
| `off`（默认） | 打开面板即可操作，不要求密码 |
| `local_only` | 只对「回环直连且未经反代」的请求免密；经 FNOS 应用入口（含 FN Connect）进来的请求仍要密码 |
| `always` | 一律要求密码（首次启动会展示一次性初始密码） |

> **免密风险（务必知悉）**：默认 `off` 时，**任何能打开该入口的人都能操作本应用** ——
> 包括触发一轮任务、修改端口、查看实时画面与截图。面板入口可通过 FNOS 应用中心
> （含 FN Connect）在远程打开；如果这台 NAS 还有别人能用，请把 `auth.mode` 改成
> `always`（或至少 `local_only`）。

认证代码路径不会因为免密被删除：`auth.json` 与 `initial_password.txt` 始终以
**0600** 落盘并在安装/升级/启动时收紧权限；面板自检页会显示当前认证模式与上述风险提示，
启动日志也会写一行 `warn:` 级同样的提示。

## 风险声明

本项目是**非官方**第三方工具。腾讯《START 软件许可及服务协议》与游戏用户协议
均将「使用非腾讯授权的第三方工具接入」列为禁止行为，使用本工具**存在被临时或
永久封禁账号的风险**。请只用测试账号、自担风险，不用于商业分发。

## 许可证与来源

本项目以 **GPL-3.0** 发布，全文见 [LICENSE](LICENSE)。它是以下两个 GPL-3.0 项目的
衍生作品，版权归各自作者与贡献者所有：

- [moesnow/March7thAssistant](https://github.com/moesnow/March7thAssistant) —— 自动化外壳与任务模型的来源
- [Nosafari/March7thAssistant-fnos](https://github.com/Nosafari/March7thAssistant-fnos) —— FNOS 原生 FPK 结构与面板形态的蓝本

另参考 [duorua/narutomobile](https://github.com/duorua/narutomobile)（AGPL-3.0）的**任务流程思想**：
本仓**不复制**其代码、pipeline JSON 或图像模板资产。若将来复制其任何受版权保护的表达，
整个衍生作品须改为 AGPL-3.0 分发。

详见 [NOTICE](NOTICE)。

## 网关入口（unix socket）

面板在 `$APPDEST/panel.sock` 上额外监听 unix socket，供 FNOS 应用中心入口（`/app/com.naruto.fnos`）转发；
TCP `127.0.0.1:<端口>` 与 socket 同时服务同一批接口。**经网关进来的请求一律视为非本机直连**
（不享受免密、不享受免确认码），心跳接口只对本机直连开放。

socket 模式默认 `0660`（依本机已装应用多数派）。若真机从应用入口打开返回 502，先把
`src/naruto_fnos/gateway.py` 的 `SOCKET_MODE` 改成 `0o666` 再打包重试，不要改监听逻辑。
