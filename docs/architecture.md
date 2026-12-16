# 架构说明（占位）

本仓当前处于阶段 2（仓库骨架与 CI 门禁）。本文件记录已定口径与待决事项，
详细设计以架构师维护的设计文档为准。

## 分层

```
panel（网页）  ──只读监看──▶  shell（FPK 生命周期 / 进程 / 密钥权限）
                                    │
scheduler（计划、单实例锁、超时） ──▶ task（邮箱 → 活跃宝箱 → 月签到/一乐拉面）
                                    │
                              session（两层会话） ──▶ driver（launch / capture_frame / click / observe）
                                                          │
                                                  无头 Chromium / CDP ──▶ START 云游戏网页版
```

单向依赖：`task` 只依赖 `driver`/`session` 的抽象，不直接碰 CDP；
面板只展示状态，不承担游戏操作。

## 待决事项

- **面板端口**：默认推荐值与 FNOS 应用中心 / FN Connect 反代能否跟随运行时可配置端口，
  由架构师在阶段 2 核实定稿。在此之前 `config.DEFAULT_PORT` 与 manifest 的
  `service_port` 都是占位值，代码中不得再出现其它端口字面量。
- 面板远程访问：保持只绑 `127.0.0.1`，远程只经 FNOS 应用入口转发。
- 端到端实机验收（安装/升级/卸载、游戏层采集与点击）移交阶段 5。
