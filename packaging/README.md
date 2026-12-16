# FPK 打包（fnpack）

产物是飞牛 fnOS 原生应用包 `com.naruto.fnos_<version>.fpk`。

## 口径

- **用 fnpack 打包，不用 FPK Studio**（用户 2026-12-15 拍板）。
- **不在 CI 里打包**：fnpack 依赖 fnOS 环境，GitHub runner 跑不了。
  打包在 fnOS 主机上手工执行，产物上传 GitHub Release，用户在应用中心手动安装。
- thirdparty / community build 模式，**不需要飞牛开发者证书**。
- `*.fpk` 不入库（见 `.gitignore`），只走 Release。

## 目录

```
packaging/
  build-fpk.sh        打包脚本（占位，打包逻辑待外壳任务落地）
  fpk/
    manifest          FPK 清单（占位）
    cmd/              生命周期回调：main / install / upgrade / uninstall / config
    config/           privilege（运行用户）、resource（数据共享）
    wizard/install    安装向导（JSON）
```

## 待定：面板端口

manifest 的 `service_port` 是平台侧声明的**入口端口**，而面板实际监听端口由用户在
数据目录配置里修改（见 `src/naruto_fnos/config.py` 的 `DEFAULT_PORT`）。两者关系取决于
FNOS 应用中心 / FN Connect 反代是按 manifest 固定端口转发、还是能跟随运行时配置 ——
**该结论由架构师在阶段 2 核实定稿**，未定之前 manifest 里的端口只是占位值。

## 生命周期注意事项（来自 S12 实机 spike 的教训）

升级时 FNOS 的回调顺序是 `uninstall_callback → install_callback → upgrade_callback`，
因此状态机**不能依赖回调顺序或平台环境变量**，只能依据数据目录内的状态文件：

- `uninstall_callback` 只写 `uninstalled_at`，不删历史；
- `install_callback` 若已有旧记录，先把 `{version, installed_at}` 快照到 `previous_install`，
  再写新的 `version/installed_at`，并清 `uninstalled_at`；
- `upgrade_callback` 若 `previous_install.version` ≠ 当前版本，则
  `upgraded_from=旧版本`、`installed_at` 还原为旧值、写 `upgraded_at`、清 `previous_install`；
  版本相同按「卸载后重装」处理，不写升级字段；
- 每个回调重复执行结果一致（幂等）。

以及：安装与面板启动时都要把 `initial_password.txt`、`auth.json` 收紧为 **0600**
（实机 spike 记录过 0700 的缺陷 `DEFECT-secret-mode-0600`）。
