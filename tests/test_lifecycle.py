"""生命周期状态机测试：迁移自 spike 0.0.4/0.0.5 的实机验证场景。

覆盖：首次安装、真实升级（正常顺序）、升级后真卸载再重装同版本、
upgrade 先于 install 的反向顺序、重复回调幂等、无状态直接升级、
以及 secret 文件 0600 收紧（不改内容）。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from naruto_fnos.shell import lifecycle

V1 = "0.0.1"
V2 = "0.0.5"
T0 = "2026-12-16T10:00:00+08:00"
T1 = "2026-12-16T11:00:00+08:00"


def read_state(data_dir: Path) -> dict[str, object]:
    raw = json.loads((data_dir / "install_state.json").read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


def test_fresh_install_writes_base_state(tmp_path: Path) -> None:
    mode = lifecycle.install(tmp_path, V1, now=T0)
    state = read_state(tmp_path)
    assert mode == lifecycle.MODE_FRESH
    assert state["version"] == V1
    assert state["installed_at"] == T0
    assert "upgraded_from" not in state
    assert "upgraded_at" not in state
    assert "previous_install" not in state


def test_upgrade_keeps_installed_at_and_records_source(tmp_path: Path) -> None:
    """真实顺序：uninstall（内部子步骤）→ install（快照）→ upgrade。"""
    lifecycle.install(tmp_path, V1, now=T0)
    lifecycle.uninstall(tmp_path, now=T1)  # 升级内部卸载子步骤
    install_mode = lifecycle.install(tmp_path, V2, now=T1)
    upgrade_mode = lifecycle.upgrade(tmp_path, V2, now=T1)

    state = read_state(tmp_path)
    assert install_mode == lifecycle.MODE_UPGRADE
    assert upgrade_mode == lifecycle.MODE_UPGRADE
    assert state["version"] == V2
    assert state["installed_at"] == T0, "升级不得重置首次安装时间"
    assert state["upgraded_from"] == V1
    assert state["upgraded_at"] == T1
    assert "previous_install" not in state
    assert "uninstalled_at" not in state


def test_repeat_install_is_idempotent_and_keeps_snapshot(tmp_path: Path) -> None:
    lifecycle.install(tmp_path, V1, now=T0)
    lifecycle.uninstall(tmp_path, now=T1)
    lifecycle.install(tmp_path, V2, now=T1)
    before = read_state(tmp_path)

    mode = lifecycle.install(tmp_path, V2, now=T1)
    after = read_state(tmp_path)

    assert mode == lifecycle.MODE_REPEAT
    assert after["installed_at"] == before["installed_at"]
    assert after["previous_install"] == before["previous_install"]


def test_repeat_upgrade_keeps_upgraded_at(tmp_path: Path) -> None:
    lifecycle.install(tmp_path, V1, now=T0)
    lifecycle.uninstall(tmp_path, now=T1)
    lifecycle.install(tmp_path, V2, now=T1)
    lifecycle.upgrade(tmp_path, V2, now=T1)

    mode = lifecycle.upgrade(tmp_path, V2, now="2026-12-16T12:00:00+08:00")
    state = read_state(tmp_path)

    assert mode == lifecycle.MODE_IDEMPOTENT
    assert state["upgraded_at"] == T1, "重复升级回调不得刷新 upgraded_at"


def test_uninstall_then_reinstall_same_version_starts_new_lineage(tmp_path: Path) -> None:
    lifecycle.install(tmp_path, V1, now=T0)
    lifecycle.upgrade(tmp_path, V1, now=T0)
    lifecycle.install(tmp_path, V1, now=T1)
    lifecycle.uninstall(tmp_path, now=T1)
    lifecycle.install(tmp_path, V1, now=T1)
    lifecycle.upgrade(tmp_path, V1, now=T1)

    state = read_state(tmp_path)
    assert state["version"] == V1
    assert state["installed_at"] == T1
    assert "previous_install" not in state
    assert "upgraded_from" not in state, "同版本重装不是升级，不得残留升级字段"


def test_real_uninstall_writes_marker_and_preserves_history(tmp_path: Path) -> None:
    lifecycle.install(tmp_path, V1, now=T0)
    assert lifecycle.uninstall(tmp_path, now=T1) is True
    state = read_state(tmp_path)

    assert state["uninstalled_at"] == T1
    assert state["installed_at"] == T0
    assert state["version"] == V1

    # 重复卸载保留首次标记
    lifecycle.uninstall(tmp_path, now="2026-12-16T13:00:00+08:00")
    assert read_state(tmp_path)["uninstalled_at"] == T1


def test_upgrade_before_install_converges_from_old_state(tmp_path: Path) -> None:
    lifecycle.install(tmp_path, V1, now=T0)

    mode = lifecycle.upgrade(tmp_path, V2, now=T1)
    state = read_state(tmp_path)

    assert mode == lifecycle.MODE_UPGRADE_BEFORE_INSTALL
    assert state["version"] == V2
    assert state["installed_at"] == T0
    assert state["upgraded_from"] == V1

    assert lifecycle.install(tmp_path, V2, now=T1) == lifecycle.MODE_REPEAT
    assert read_state(tmp_path)["installed_at"] == T0


def test_upgrade_without_install_is_noop(tmp_path: Path) -> None:
    mode = lifecycle.upgrade(tmp_path, V2, now=T1)
    assert mode == lifecycle.MODE_NO_STATE
    assert not (tmp_path / "install_state.json").exists(), "无安装记录时不得凭空造状态"


def test_state_file_is_0600(tmp_path: Path) -> None:
    lifecycle.install(tmp_path, V1, now=T0)
    mode = (tmp_path / "install_state.json").stat().st_mode & 0o777
    assert mode == 0o600


def test_install_hardens_existing_secrets_without_touching_content(tmp_path: Path) -> None:
    """0.0.5 修的缺陷：已有 secret 被平台改成 0700 后必须收紧回 0600。"""
    secret = tmp_path / "initial_password.txt"
    secret.write_text("dummy-initial\n", encoding="utf-8")
    os.chmod(secret, 0o700)
    auth = tmp_path / "auth.json"
    auth.write_text('{"salt": "00", "hash": "00"}\n', encoding="utf-8")
    os.chmod(auth, 0o700)

    lifecycle.install(tmp_path, V1, now=T0)

    assert secret.stat().st_mode & 0o777 == 0o600
    assert auth.stat().st_mode & 0o777 == 0o600
    assert secret.read_text(encoding="utf-8") == "dummy-initial\n", "只改权限，不改内容"


def test_run_writes_lifecycle_log_without_secrets(tmp_path: Path) -> None:
    dest = tmp_path / "appdest"
    dest.mkdir()
    (dest / "VERSION").write_text(V1 + "\n", encoding="utf-8")
    data = tmp_path / "data"

    lifecycle.run("install", data_dir=data, dest=dest, now=T0)
    lifecycle.run("uninstall", data_dir=data, dest=dest, now=T1)

    log = (data / "logs" / "lifecycle.log").read_text(encoding="utf-8")
    assert f"install version={V1}" in log
    assert "uninstall (data retained)" in log
    assert (data / "logs" / "lifecycle.log").stat().st_mode & 0o777 == 0o600
