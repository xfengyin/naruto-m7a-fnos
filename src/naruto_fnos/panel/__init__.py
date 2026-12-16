"""面板服务端（HTTP + 认证 + 二维码状态机）。

对外只暴露三个入口：`build_context`（准备数据目录与初始密码）、
`build_server`（按配置端口建服务）、`main`（FPK 里由 `cmd/main` 拉起）。
"""

from __future__ import annotations

from naruto_fnos.panel.server import PanelContext, PanelServer, build_context, build_server, main

__all__ = ["PanelContext", "PanelServer", "build_context", "build_server", "main"]
