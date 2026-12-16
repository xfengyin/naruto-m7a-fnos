"""配置层测试：端口校验、保留端口、持久化与回落。"""

import json
from pathlib import Path

import pytest

from naruto_fnos import config


def test_default_port_is_not_reserved() -> None:
    """推荐默认端口必须避开黑名单 —— 用户明确要求推荐值不能撞常见软件。"""
    assert config.DEFAULT_PORT not in config.RESERVED_PORTS
    assert config.MIN_PORT <= config.DEFAULT_PORT <= config.MAX_PORT


def test_validate_port_accepts_int_and_numeric_str() -> None:
    assert config.validate_port(18765) == 18765
    assert config.validate_port("18765") == 18765
    assert config.validate_port(" 20000 ") == 20000


@pytest.mark.parametrize(
    "port",
    [80, 443, 3000, 8080, 8090, 8888, 9000, 9090, 32400, 3100],
)
def test_validate_port_rejects_reserved(port: int) -> None:
    with pytest.raises(config.ConfigError):
        config.validate_port(port)


@pytest.mark.parametrize("port", [0, 1023, 65536, -1])
def test_validate_port_rejects_out_of_range(port: int) -> None:
    with pytest.raises(config.ConfigError):
        config.validate_port(port)


@pytest.mark.parametrize("value", [True, False, None, 18765.5, "abc", "", [18765]])
def test_validate_port_rejects_bad_types(value: object) -> None:
    with pytest.raises(config.ConfigError):
        config.validate_port(value)


def test_load_settings_falls_back_when_missing(tmp_path: Path) -> None:
    assert config.load_settings(tmp_path) == config.default_settings()


def test_load_settings_falls_back_on_broken_json(tmp_path: Path) -> None:
    config.settings_path(tmp_path).write_text("{not json", encoding="utf-8")
    assert config.load_settings(tmp_path) == config.default_settings()


def test_load_settings_falls_back_on_reserved_port(tmp_path: Path) -> None:
    """配置文件里被手改成保留端口时回落默认值，而不是让面板起不来。"""
    path = config.settings_path(tmp_path)
    path.write_text(json.dumps({config.PORT_KEY: 8080}), encoding="utf-8")
    assert config.load_settings(tmp_path)[config.PORT_KEY] == config.DEFAULT_PORT


def test_save_and_load_roundtrip(tmp_path: Path) -> None:
    written = config.save_settings(tmp_path, {config.PORT_KEY: 20000})
    assert written.is_file()
    assert config.load_settings(tmp_path)[config.PORT_KEY] == 20000
    raw = json.loads(written.read_text(encoding="utf-8"))
    assert raw[config.PORT_KEY] == 20000


def test_save_settings_rejects_reserved_port(tmp_path: Path) -> None:
    with pytest.raises(config.ConfigError):
        config.save_settings(tmp_path, {config.PORT_KEY: 8090})
    assert not config.settings_path(tmp_path).exists()


def test_set_port_persists_and_validates(tmp_path: Path) -> None:
    assert config.set_port(tmp_path, 21000) == 21000
    assert config.load_settings(tmp_path)[config.PORT_KEY] == 21000
    with pytest.raises(config.ConfigError):
        config.set_port(tmp_path, 443)
    # 非法值不得覆盖已生效的端口
    assert config.load_settings(tmp_path)[config.PORT_KEY] == 21000
