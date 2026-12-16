"""把应用中心配置里的端口同步进 settings.json（config_callback 调用）。

契约（`docs/api-contract.md` 1 节）：首次默认值来自 `wizard/config` 的 `port`
字段，安装/配置回调写入 `settings.json`。平台把配置值以环境变量交给回调，
但变量名尚未在真机上确认，所以这里按「候选名列表」探测；一个都没有时**不猜**，
只记一条日志并返回 `skipped:no_port`，等阶段 5 实机确认变量名后再收紧。
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path
from naruto_fnos import config

APPNAME = "com.naruto.fnos"

PORT_ENV_CANDIDATES = (
    "NARUTO_CONFIG_PORT",
    "TRIM_CONFIG_PORT",
    "TRIM_APP_PORT",
    "TRIM_PORT",
)


def resolve_env_port(environ: Mapping[str, str]) -> str | None:
    """按候选名找端口值；找不到返回 None。"""
    for name in PORT_ENV_CANDIDATES:
        value = environ.get(name)
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


def apply(environ: Mapping[str, str], data_dir: Path) -> str:
    """把环境里的端口写入 settings.json；返回结果标记（供日志）。"""
    value = resolve_env_port(environ)
    if value is None:
        return "skipped:no_port"
    try:
        port = config.set_panel_port(data_dir, value)
    except config.PortError as exc:
        return f"rejected:{exc.code}"
    return f"applied:{port}"


def main(argv: list[str] | None = None) -> int:
    """`python -m naruto_fnos.shell.port_sync`（config_callback 用）。"""
    data_dir = Path(
        os.environ.get("NARUTO_DATA_DIR")
        or os.environ.get("TRIM_PKGVAR")
        or f"/vol1/@appdata/{APPNAME}"
    )
    result = apply(os.environ, data_dir)
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
