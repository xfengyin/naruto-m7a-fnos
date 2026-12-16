"""端口配置层测试：权威存储、回落、入口模式与错误码（契约 §1）。"""

from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest

from naruto_fnos import config


def write_settings(data_dir: Path, payload: dict) -> None:
    (data_dir / "settings.json").write_text(json.dumps(payload), encoding="utf-8")


def test_defaults_when_settings_missing(tmp_path: Path) -> None:
    panel = config.load_panel_config(tmp_path)
    assert panel.port == config.DEFAULT_PORT
    assert panel.port_source == "panel"
    assert panel.port_editable is True
    assert panel.entry_mode == "socket"
    assert panel.port_error is None


def test_settings_panel_port_is_authoritative(tmp_path: Path) -> None:
    write_settings(tmp_path, {"panel": {"host": "127.0.0.1", "port": 18767}})
    assert config.load_panel_config(tmp_path).port == 18767


def test_legacy_panel_port_key_is_supported(tmp_path: Path) -> None:
    write_settings(tmp_path, {config.PORT_KEY: 18768})
    assert config.load_panel_config(tmp_path).port == 18768


def test_invalid_port_falls_back_with_error_code(tmp_path: Path) -> None:
    write_settings(tmp_path, {"panel": {"port": 8080}})
    panel = config.load_panel_config(tmp_path)
    assert panel.port == config.DEFAULT_PORT
    assert panel.port_error == config.E_PORT_RESERVED


def test_broken_settings_falls_back_without_crashing(tmp_path: Path) -> None:
    (tmp_path / "settings.json").write_text("{not json", encoding="utf-8")
    panel = config.load_panel_config(tmp_path)
    assert panel.port == config.DEFAULT_PORT
    assert panel.port_error is None


def test_entry_mode_port_makes_port_read_only(tmp_path: Path) -> None:
    config.ensure_entry_mode(tmp_path, "port")
    panel = config.load_panel_config(tmp_path)
    assert panel.port_editable is False
    assert panel.port_source == "appcenter"
    assert panel.entry_mode == "port"


def test_needs_restart_compares_running_port(tmp_path: Path) -> None:
    write_settings(tmp_path, {"panel": {"port": 18767}})
    assert config.load_panel_config(tmp_path, running_port=18765).needs_restart is True
    assert config.load_panel_config(tmp_path, running_port=18767).needs_restart is False


@pytest.mark.parametrize(
    ("value", "code"),
    [
        (8000, config.E_PORT_RESERVED),
        (8090, config.E_PORT_RESERVED),
        (70000, config.E_PORT_OUT_OF_RANGE),
        (80, config.E_PORT_OUT_OF_RANGE),
        ("abc", config.E_PORT_INVALID),
        (True, config.E_PORT_INVALID),
    ],
)
def test_port_error_codes(tmp_path: Path, value: object, code: str) -> None:
    with pytest.raises(config.PortError) as excinfo:
        config.set_panel_port(tmp_path, value)
    assert excinfo.value.code == code
    assert not (tmp_path / "settings.json").exists(), "校验失败不得落盘"


def test_set_panel_port_rejects_port_in_use(tmp_path: Path) -> None:
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    holder.bind(("127.0.0.1", 0))
    holder.listen(1)
    busy_port = holder.getsockname()[1]
    try:
        with pytest.raises(config.PortError) as excinfo:
            config.set_panel_port(tmp_path, busy_port)
        assert excinfo.value.code == config.E_PORT_IN_USE
        assert not (tmp_path / "settings.json").exists(), "端口被占用时不得落盘"
    finally:
        holder.close()


def test_set_panel_port_persists_after_bind_test(tmp_path: Path) -> None:
    port = config.set_panel_port(tmp_path, 18769)
    assert port == 18769
    raw = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert raw["panel"]["port"] == 18769
    assert raw["panel"]["host"] == "127.0.0.1"
    assert raw[config.PORT_KEY] == 18769


def test_read_only_mode_rejects_write(tmp_path: Path) -> None:
    config.ensure_entry_mode(tmp_path, "port")
    with pytest.raises(config.PortError) as excinfo:
        config.set_panel_port(tmp_path, 18770)
    assert excinfo.value.code == config.E_PORT_READ_ONLY


def test_settings_file_is_0644(tmp_path: Path) -> None:
    """契约要求 settings.json 原子写 0644（非密钥文件，便于用户排查）。"""
    config.set_panel_port(tmp_path, 18771)
    assert (tmp_path / "settings.json").stat().st_mode & 0o777 == 0o644
