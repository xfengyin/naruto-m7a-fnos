"""FNOS 应用入口网关：unix socket 的单一来源。

已装应用的实证（本机 `/vol1/@appcenter/*/`）：

- socket 文件放在 **`$APPDEST/<gatewaySocket>`**（ClaudeCode/clash/dianciniu/meowtv/scnet 都是这样），
  与 `app/ui/config` 里声明的 `gatewaySocket` 同名；
- 权限多为 `0660`、属主为应用运行用户（clash 是用指向 `$APPDATA` 的软链，我们不采用）；
- 网关进程（root）通过该 socket 转发 `/app/<appname>` 前缀的请求。

**平台前缀约定（2026-12-16 真机事故）**：网关 `/app/` 路径对带点 appname 一律用**短横线**——
tgpa（appname `com.tencent.tgpa.turborxnas`）的前缀是 `/app/com-tencent-tgpa-turborxnas`，
cn.scnet.client → `/app/cn-scnet-client`、clash → `/app/clash-for-fnos` 同规。用点号前缀
`/app/com.naruto.fnos` 的 socket 应用会被 trim_http_cgi 全量重扫**跳过不注册**（info.log：
`app name [com.naruto.fnos] has socket prefix [/app/com.naruto.fnos] but it is not valid`），
门户点开即网关 404。因此本模块的 GATEWAY_PREFIX 必须是**短横线形态**（不再由 APPNAME 推导），
且统一只认短横线、不保留点号兼容（架构裁定）。

因此本模块只定义常量，`app/ui/config`、面板监听、CI 交叉校验都从这里取，避免「配置写了
panel.sock、代码没建」这类漂移。
"""

from __future__ import annotations

import stat
from pathlib import Path

APPNAME = "com.naruto.fnos"
GATEWAY_SOCKET_NAME = "panel.sock"
# 平台网关合法形态：带点 appname → 前缀用短横线（tgpa/cn.scnet.client/clash 实证）。
# 0.1.3 事故：点号前缀 /app/com.naruto.fnos 不被 trim_http_cgi 注册，门户点开即网关 404。
# 架构裁定（2026-12-16）：统一只认短横线，不保留点号兼容（平台层点号永远 404，
# 直连层也不留双前缀攻击面）；_normalized_path 只剥 GATEWAY_PREFIX 一处。
GATEWAY_PREFIX = "/app/com-naruto-fnos"
SOCKET_MODE = 0o660
# nginx worker 是 `user www-data;`，`/app/` 经 trim_http_cgi 转发；已装 `cn.scnet.client/app.sock`
# 就是 `660 root:www-data` —— 反代侧真实连接身份是 www-data，所以组必须给 www-data。
# 若平台不允许改组（或该组不存在），退回 0666 并在日志里说明（fnmedia-ext 就是 0666）。
SOCKET_GROUP = "www-data"
FALLBACK_SOCKET_MODE = 0o666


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


def apply_socket_permissions(path: Path) -> str:
    """把 socket 设为 `0660 <运行用户>:www-data`；改组失败则退回 0666。

    返回实际生效的形态字符串（写日志用，不含任何密钥）。
    """
    import grp
    import os

    try:
        gid = grp.getgrnam(SOCKET_GROUP).gr_gid
    except KeyError:
        gid = None
    if gid is not None:
        try:
            os.chown(path, -1, gid)
            os.chmod(path, SOCKET_MODE)
            return f"mode={oct(SOCKET_MODE)} group={SOCKET_GROUP}"
        except OSError:
            pass
    try:
        os.chmod(path, FALLBACK_SOCKET_MODE)
    except OSError:
        pass
    return f"mode={oct(FALLBACK_SOCKET_MODE)} (group {SOCKET_GROUP} unavailable)"
