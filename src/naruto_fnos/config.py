"""配置层：面板端口、监听地址与入口模式。

用户明确要求「端口不要写死，让用户可选，推荐端口要避开常见软件使用的」。
按 `docs/api-contract.md`（面板接口契约 v1，架构 2026-12-16 11:15 定稿）：

- 权威存储是数据目录的 `settings.json`；
- 面板是否可写端口由 `entry_mode` 决定：`socket`（入口走 socket 网关，与端口解耦）
  → 可写；`port`（入口退化为 `${port}`）→ 只读，改端口只在应用中心配置；
- 首次值来自 `wizard/config` 的 `port` 字段，安装/配置回调写入 `settings.json`；
- 端口冲突**不静默换端口**：先 bind 测试，失败即拒、不落盘。

代码里只有一个推荐默认值 `DEFAULT_PORT`，其它模块不得再出现端口字面量。
"""

from __future__ import annotations

import json
import os
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# 推荐默认端口：架构 2026-12-16 实测本机空闲、不在 /etc/services、不在保留清单。
DEFAULT_PORT = 18765

MIN_PORT = 1024
MAX_PORT = 65535

# 面板只绑回环地址；远程访问经 FNOS 应用入口（socket 网关或端口映射）。
PANEL_HOST = "127.0.0.1"

# FNOS 统一网关用的 unix socket 文件名 —— **唯一来源**。
# packaging/fpk/ui/config 的 gatewaySocket 必须与它逐字相等，面板也必须用这个常量
# 去 bind。两处手写就会漂移：2026-12-16 的真事故是「ui/config 写了 panel.sock，
# 代码根本没建 socket」，包装得上但入口 502。CI 的 scripts/check_gateway_socket.py 管这条。
GATEWAY_SOCKET_NAME = "panel.sock"

ENTRY_MODE_SOCKET = "socket"
ENTRY_MODE_PORT = "port"

# 面板认证模式（用户 2026-12-16 要求取消登录密码；认证代码保留为可开启开关）。
AUTH_MODE_OFF = "off"
AUTH_MODE_LOCAL_ONLY = "local_only"
AUTH_MODE_ALWAYS = "always"
AUTH_MODES: tuple[str, ...] = (AUTH_MODE_OFF, AUTH_MODE_LOCAL_ONLY, AUTH_MODE_ALWAYS)
DEFAULT_AUTH_MODE = AUTH_MODE_OFF
E_AUTH_MODE_INVALID = "auth_mode_invalid"

SOURCE_PANEL = "panel"
SOURCE_APPCENTER = "appcenter"

# 保留端口（拒绝）：契约清单 + 本机实测在用 + 常见数据库。只加不减。
RESERVED_PORTS: frozenset[int] = frozenset(
    {
        22,
        25,
        53,
        80,
        110,
        111,
        139,
        143,
        443,
        445,
        587,
        993,
        3000,
        3100,
        3306,
        3389,
        5000,
        5432,
        5666,
        5667,
        6099,
        6379,
        8000,
        8008,
        8080,
        8081,
        8088,
        8090,
        8123,
        8443,
        8888,
        9000,
        9090,
        9443,
        27017,
        32400,
    }
)

SETTINGS_FILENAME = "settings.json"
SETTINGS_SCHEMA_VERSION = 1
PORT_KEY = "panel_port"

# 契约错误码（snake_case）。
E_UNAUTHORIZED = "unauthorized"
E_PORT_INVALID = "port_invalid"
E_PORT_OUT_OF_RANGE = "port_out_of_range"
E_PORT_RESERVED = "port_reserved"
E_PORT_IN_USE = "port_in_use"
E_PORT_BIND_PERM = "port_bind_perm"
E_PORT_READ_ONLY = "port_read_only"
E_CONFIG_INVALID = "config_invalid"
E_SCAN_PENDING = "scan_pending"
E_QR_CONSUMED = "qr_consumed"
E_REFRESH_RATE_LIMITED = "refresh_rate_limited"
E_NOT_READY = "not_ready"
E_NO_FRAME = "no_frame"
E_BUSY = "busy"


class ConfigError(ValueError):
    """配置非法（端口越界、落入保留端口、类型错误等）。"""


class PortError(ConfigError):
    """端口不可用；`code` 是接口契约里的错误码。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def validate_port(value: Any) -> int:
    """校验并归一化端口。

    接受 int 或纯数字字符串；拒绝布尔、越界、落入 RESERVED_PORTS 与非法类型。
    失败抛 `PortError`（它是 `ConfigError` 子类，旧调用方仍可捕 ConfigError）。
    """
    if isinstance(value, bool):
        raise PortError(E_PORT_INVALID, "端口不能是布尔值")

    if isinstance(value, str):
        text = value.strip()
        if not text or not text.isdigit():
            raise PortError(E_PORT_INVALID, f"端口必须是整数：{value!r}")
        port = int(text)
    elif isinstance(value, int):
        port = value
    else:
        raise PortError(E_PORT_INVALID, f"端口类型不支持：{type(value).__name__}")

    if port < MIN_PORT or port > MAX_PORT:
        raise PortError(E_PORT_OUT_OF_RANGE, f"端口必须在 {MIN_PORT}-{MAX_PORT} 之间：{port}")
    if port in RESERVED_PORTS:
        raise PortError(
            E_PORT_RESERVED,
            f"端口 {port} 是常见软件端口，请换一个（建议 {DEFAULT_PORT} 附近）",
        )
    return port


# ---------------------------------------------------------------------------
# settings.json：权威存储
# ---------------------------------------------------------------------------


def settings_path(data_dir: Path) -> Path:
    """settings.json 路径。"""
    return Path(data_dir) / SETTINGS_FILENAME


def default_settings() -> dict[str, Any]:
    """默认设置（键与 settings.json 的 panel.port 对齐）。"""
    return {PORT_KEY: DEFAULT_PORT}


def read_settings_raw(data_dir: Path) -> dict[str, Any]:
    """读取 settings.json 原始内容；缺失或坏掉返回空字典（不抛错）。"""
    path = settings_path(data_dir)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _panel_section(raw: dict[str, Any]) -> dict[str, Any]:
    panel = raw.get("panel")
    return panel if isinstance(panel, dict) else {}


def _port_from_raw(raw: dict[str, Any]) -> Any:
    panel = _panel_section(raw)
    if "port" in panel:
        return panel["port"]
    # 兼容骨架期写法：顶层 panel_port。
    if PORT_KEY in raw:
        return raw[PORT_KEY]
    return None


def entry_mode(data_dir: Path) -> str:
    """入口模式：settings.json 的 entry.mode，默认 socket。"""
    raw = read_settings_raw(data_dir)
    entry = raw.get("entry")
    mode = entry.get("mode") if isinstance(entry, dict) else None
    return ENTRY_MODE_PORT if mode == ENTRY_MODE_PORT else ENTRY_MODE_SOCKET


def load_settings(data_dir: Path) -> dict[str, Any]:
    """读取端口设置；文件缺失或端口非法时回落到默认值。"""
    raw = read_settings_raw(data_dir)
    candidate = _port_from_raw(raw)
    if candidate is None:
        return default_settings()
    try:
        return {PORT_KEY: validate_port(candidate)}
    except ConfigError:
        return default_settings()


def _write_settings(data_dir: Path, payload: dict[str, Any], mode: int = 0o644) -> Path:
    """原子写 settings.json（契约要求 0644）。"""
    path = settings_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, mode)
    os.replace(tmp, path)
    return path


def save_settings(data_dir: Path, settings: dict[str, Any]) -> Path:
    """校验后写入 settings.json，返回文件路径。

    同时写 `panel.port` 与顶层 `panel_port`（兼容骨架期读取方），二者同源。
    """
    port = validate_port(settings.get(PORT_KEY, DEFAULT_PORT))
    raw = read_settings_raw(data_dir)
    panel = dict(_panel_section(raw))
    panel["host"] = PANEL_HOST
    panel["port"] = port
    raw["schema_version"] = SETTINGS_SCHEMA_VERSION
    raw["panel"] = panel
    raw[PORT_KEY] = port
    return _write_settings(data_dir, raw)


def set_port(data_dir: Path, port: Any) -> int:
    """改端口并落盘（不做 bind 测试；需要冲突检测用 `set_panel_port`）。"""
    normalized = validate_port(port)
    settings = load_settings(data_dir)
    settings[PORT_KEY] = normalized
    save_settings(data_dir, settings)
    return normalized


# ---------------------------------------------------------------------------
# 运行配置解析
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PanelConfig:
    """面板运行配置：端口、运行端口、来源、可写性与错误码。"""

    host: str
    port: int
    running_port: int
    port_source: str
    port_error: str | None
    port_editable: bool
    entry_mode: str
    needs_restart: bool
    path: Path
    auth_mode: str = DEFAULT_AUTH_MODE

    def as_dict(self) -> dict[str, Any]:
        """GET /api/config 的 panel 段（不含任何密钥）。"""
        return {
            "port": self.port,
            "running_port": self.running_port,
            "recommended_port": DEFAULT_PORT,
            "min_port": MIN_PORT,
            "max_port": MAX_PORT,
            "reserved_ports": sorted(RESERVED_PORTS),
            "bind_host": self.host,
            "needs_restart": self.needs_restart,
            "port_editable": self.port_editable,
            "port_source": self.port_source,
            "port_error": self.port_error,
            "entry_mode": self.entry_mode,
            "auth_mode": self.auth_mode,
        }


def auth_mode(data_dir: Path) -> str:
    """读认证模式；缺失或非法一律回落 off（用户要求的出厂默认）。"""
    raw = read_settings_raw(data_dir)
    auth = raw.get("auth")
    value = auth.get("mode") if isinstance(auth, dict) else None
    if isinstance(value, str) and value in AUTH_MODES:
        return value
    return DEFAULT_AUTH_MODE


def set_auth_mode(data_dir: Path, mode: str) -> str:
    """写认证模式（只接受三态之一）。"""
    if mode not in AUTH_MODES:
        raise ConfigError(f"auth.mode 只能是 {', '.join(AUTH_MODES)}")
    raw = read_settings_raw(data_dir)
    raw["schema_version"] = SETTINGS_SCHEMA_VERSION
    raw["auth"] = {"mode": mode}
    _write_settings(data_dir, raw)
    return mode


def load_panel_config(data_dir: Path, running_port: int | None = None) -> PanelConfig:
    """解析运行配置：settings.json 的 panel.port，回落 DEFAULT_PORT。"""
    data_dir = Path(data_dir)
    raw = read_settings_raw(data_dir)
    mode = entry_mode(data_dir)
    editable = mode == ENTRY_MODE_SOCKET

    candidate = _port_from_raw(raw)
    error: str | None = None
    if candidate is None:
        port = DEFAULT_PORT
    else:
        try:
            port = validate_port(candidate)
        except PortError as exc:
            port = DEFAULT_PORT
            error = exc.code

    effective_running = port if running_port is None else running_port
    return PanelConfig(
        host=PANEL_HOST,
        port=port,
        running_port=effective_running,
        port_source=SOURCE_PANEL if editable else SOURCE_APPCENTER,
        port_error=error,
        port_editable=editable,
        entry_mode=mode,
        needs_restart=port != effective_running,
        path=settings_path(data_dir),
        auth_mode=auth_mode(data_dir),
    )


def check_bind(host: str, port: int) -> None:
    """在 host:port 上试 bind；不可用抛 PortError（不静默换端口）。"""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind((host, port))
    except PermissionError as exc:
        raise PortError(E_PORT_BIND_PERM, f"没有权限绑定 {host}:{port}") from exc
    except OSError as exc:
        raise PortError(E_PORT_IN_USE, f"端口 {port} 已被占用，请换一个；不会自动改端口") from exc
    finally:
        probe.close()


def set_panel_port(data_dir: Path, value: Any) -> int:
    """面板改端口：校验 → 只读检查 → bind 测试 → 原子落盘。

    任一步失败**不落盘**（契约 §1 的写入顺序）。
    """
    if entry_mode(data_dir) != ENTRY_MODE_SOCKET:
        raise PortError(E_PORT_READ_ONLY, "当前入口模式为端口入口，改端口请到 FNOS 应用中心配置")
    port = validate_port(value)
    check_bind(PANEL_HOST, port)
    raw = read_settings_raw(data_dir)
    panel = dict(_panel_section(raw))
    panel["host"] = PANEL_HOST
    panel["port"] = port
    raw["schema_version"] = SETTINGS_SCHEMA_VERSION
    raw["panel"] = panel
    raw[PORT_KEY] = port
    _write_settings(data_dir, raw)
    return port


def ensure_entry_mode(data_dir: Path, mode: str) -> None:
    """写入入口模式（安装/配置回调按 wizard 的 entry.mode 调用）。"""
    chosen = ENTRY_MODE_PORT if mode == ENTRY_MODE_PORT else ENTRY_MODE_SOCKET
    raw = read_settings_raw(data_dir)
    raw["schema_version"] = SETTINGS_SCHEMA_VERSION
    raw["entry"] = {"mode": chosen}
    _write_settings(data_dir, raw)


def port_status(data_dir: Path, running_port: int | None = None) -> dict[str, Any]:
    """端口自检摘要（无密钥），供自检页与启动日志使用。"""
    panel = load_panel_config(data_dir, running_port)
    bind_error: str | None = None
    try:
        check_bind(panel.host, panel.port)
    except PortError as exc:
        bind_error = exc.code
    payload = panel.as_dict()
    payload["bind_error"] = bind_error
    payload["config_path"] = str(panel.path)
    return payload
