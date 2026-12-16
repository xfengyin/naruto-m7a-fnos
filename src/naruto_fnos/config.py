"""配置层：面板端口等运行时设置。

用户明确要求「端口不要写死，让用户可选，推荐端口要避开常见软件使用的」，
因此端口是数据目录内配置文件里的一项，代码里只保留一个**推荐默认值**，
不是硬编码的服务端口。所有读写都走本模块，便于统一校验与测试。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

# 推荐默认端口：待架构师在阶段 2 核实与 FNOS 自身/常见软件无冲突后定稿。
# 在此之前它是唯一权威来源 —— 其它模块不得再出现端口字面量。
DEFAULT_PORT = 18765

MIN_PORT = 1024
MAX_PORT = 65535

# 常见软件 / 平台服务端口黑名单：既包含通用服务（HTTP、数据库、媒体服务器），
# 也包含本机实际在用的端口（Gitea 3100、GLPI 8088、m7a 8090 等），
# 避免用户随手填到已被占用的端口上，导致「面板起不来但看不出原因」。
RESERVED_PORTS: frozenset[int] = frozenset(
    {
        22,  # SSH
        25,
        53,  # DNS
        80,
        110,
        143,
        443,
        587,
        993,  # 邮件
        3000,  # Node/开发服务器
        3100,  # Gitea（本机在用）
        3306,  # MySQL
        3389,  # RDP
        5432,  # PostgreSQL
        5666,  # fnOS 应用中心
        6379,  # Redis
        8000,
        8008,
        8080,
        8081,
        8088,  # 常见 FPK 服务端口（m7a 同款）
        8090,  # 本项目早前占位端口，已弃用
        8123,
        8443,
        8888,
        9000,
        9090,
        9443,
        27017,  # MongoDB
        32400,  # Plex
    }
)

SETTINGS_FILENAME = "settings.json"
PORT_KEY = "panel_port"


class ConfigError(ValueError):
    """配置非法（端口越界、落入保留端口、类型错误等）。"""


def validate_port(value: Any) -> int:
    """校验并归一化端口。

    接受 int 或纯数字字符串；拒绝：非整数、布尔、越界、落入 RESERVED_PORTS。
    返回归一化后的 int。
    """
    if isinstance(value, bool):
        raise ConfigError("端口不能是布尔值")

    if isinstance(value, str):
        text = value.strip()
        if not text.isdigit():
            raise ConfigError(f"端口必须是整数：{value!r}")
        port = int(text)
    elif isinstance(value, int):
        port = value
    else:
        raise ConfigError(f"端口类型不支持：{type(value).__name__}")

    if port < MIN_PORT or port > MAX_PORT:
        raise ConfigError(f"端口必须在 {MIN_PORT}-{MAX_PORT} 之间：{port}")
    if port in RESERVED_PORTS:
        raise ConfigError(f"端口 {port} 是常见软件端口，请换一个（建议 {DEFAULT_PORT} 附近）")
    return port


def default_settings() -> dict[str, Any]:
    """返回默认设置。"""
    return {PORT_KEY: DEFAULT_PORT}


def settings_path(data_dir: Path) -> Path:
    """设置文件路径。"""
    return Path(data_dir) / SETTINGS_FILENAME


def load_settings(data_dir: Path) -> dict[str, Any]:
    """读取设置；文件缺失或端口非法时回落到默认值。

    回落而不是抛错：一个坏掉的配置文件不应该让面板起不来，
    但调用方可以通过返回值与 default_settings() 比较得知是否发生了回落。
    """
    path = settings_path(data_dir)
    settings = default_settings()
    if not path.is_file():
        return settings

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return settings
    if not isinstance(raw, dict):
        return settings

    if PORT_KEY in raw:
        try:
            settings[PORT_KEY] = validate_port(raw[PORT_KEY])
        except ConfigError:
            settings[PORT_KEY] = DEFAULT_PORT
    return settings


def save_settings(data_dir: Path, settings: dict[str, Any]) -> Path:
    """校验后写入设置文件（原子替换），返回文件路径。"""
    port = validate_port(settings.get(PORT_KEY, DEFAULT_PORT))
    payload = dict(settings)
    payload[PORT_KEY] = port

    path = settings_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def set_port(data_dir: Path, port: Any) -> int:
    """改端口并落盘，返回归一化后的端口。

    端口变更需要重启服务生效 —— 这里只负责持久化，重启动作由外壳/面板负责。
    """
    normalized = validate_port(port)
    settings = load_settings(data_dir)
    settings[PORT_KEY] = normalized
    save_settings(data_dir, settings)
    return normalized
