"""FNOS 应用入口网关：unix socket 的单一来源。

已装应用的实证（本机 `/vol1/@appcenter/*/`）：

- socket 文件放在 **`$APPDEST/<gatewaySocket>`**（ClaudeCode/clash/dianciniu/meowtv/scnet 都是这样），
  与 `app/ui/config` 里声明的 `gatewaySocket` 同名；
- 权限多为 `0660`、属主为应用运行用户（clash 是用指向 `$APPDATA` 的软链，我们不采用）；
- 网关进程（root）通过该 socket 转发 `/app/<appname>` 前缀的请求。

因此本模块只定义常量，`app/ui/config`、面板监听、CI 交叉校验都从这里取，避免「配置写了
panel.sock、代码没建」这类漂移。
"""

from __future__ import annotations

import stat
from pathlib import Path

APPNAME = "com.naruto.fnos"
GATEWAY_SOCKET_NAME = "panel.sock"
GATEWAY_PREFIX = f"/app/{APPNAME}"
SOCKET_MODE = 0o660


def socket_path(app_dest: Path) -> Path:
    """网关 socket 的绝对路径（与 ui/config 的 gatewaySocket 同名）。"""
    return Path(app_dest) / GATEWAY_SOCKET_NAME


def prepare_socket_path(app_dest: Path) -> Path:
    """准备 socket 路径：清掉陈旧 socket；遇到非 socket 的同名文件则拒绝（不误删）。"""
    path = socket_path(app_dest)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() or path.is_symlink():
        mode = path.lstat().st_mode
        if stat.S_ISSOCK(mode):
            path.unlink()  # 上次进程退出没清理干净
        else:
            raise GatewayPathError(f"{path} 已存在且不是 socket，拒绝覆盖")
    return path


class GatewayPathError(RuntimeError):
    """socket 路径被非 socket 文件占用。"""
