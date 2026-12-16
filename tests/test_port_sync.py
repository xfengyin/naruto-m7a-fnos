"""config_callback 的端口同步：候选环境变量、保留端口拒绝、无变量时不猜。"""

from __future__ import annotations

from pathlib import Path

from naruto_fnos import config
from naruto_fnos.shell import port_sync


def test_no_port_env_is_skipped(tmp_path: Path) -> None:
    assert port_sync.apply({}, tmp_path) == "skipped:no_port"
    assert not (tmp_path / "settings.json").exists()


def test_port_env_is_applied(tmp_path: Path) -> None:
    result = port_sync.apply({"TRIM_APP_PORT": "18793"}, tmp_path)
    assert result == "applied:18793"
    assert config.load_panel_config(tmp_path).port == 18793


def test_reserved_port_env_is_rejected_without_writing(tmp_path: Path) -> None:
    result = port_sync.apply({"TRIM_APP_PORT": "8080"}, tmp_path)
    assert result == "rejected:port_reserved"
    assert not (tmp_path / "settings.json").exists()
