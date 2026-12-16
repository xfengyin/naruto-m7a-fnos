"""FNOS 生命周期状态机（从 spike 0.0.4/0.0.5 已实机验证的回调迁移为 Python）。

设计要点（沿用已验证结论，不改行为）：

- 状态只来自数据目录内的 `install_state.json`，**不读** `TRIM_APP_STATUS` /
  `TRIM_OLD_APPVER`，也**不假设**回调顺序。
- `installed_at` 是「本次安装谱系」的首次安装时间；升级回调把它还原成快照里的值。
- 安装回调在有旧记录时，先把 `{version, installed_at}` 快照到 `previous_install`，
  再写新记录；同版本且未卸载的重复回调保持幂等。
- 升级回调比较快照版本与当前版本：不同 → 真升级（写 `upgraded_from`/`upgraded_at`
  并还原 `installed_at`）；相同 → 卸载后重装，不写升级字段。
- 卸载回调只写 `uninstalled_at`（保留首次值），不清历史。
- 安装/升级后把已存在的 `initial_password.txt`、`auth.json` 收紧为 0600，
  **不读取、不改写内容**（0.0.5 修的权限缺陷）。
- 反向顺序（upgrade 先于 install）也能从旧状态收敛，后续 install 是幂等重放。

状态文件权限 0600、原子替换；日志只写版本号/模式，不写任何密钥。
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

APPNAME = "com.naruto.fnos"
STATE_FILENAME = "install_state.json"
LOG_FILENAME = "lifecycle.log"
SECRET_FILENAMES = ("initial_password.txt", "auth.json")

MODE_FRESH = "fresh"
MODE_REPEAT = "repeat"
MODE_UPGRADE = "upgrade"
MODE_REINSTALL = "reinstall"
MODE_IDEMPOTENT = "idempotent"
MODE_UPGRADE_BEFORE_INSTALL = "upgrade_before_install"
MODE_NOOP = "noop"
MODE_NO_STATE = "no_state"

UPGRADE_FIELDS = ("upgraded_from", "upgraded_at")
LEGACY_FIELDS = ("pending_upgrade", "previous_installation")


def now_iso() -> str:
    """带时区的秒级 ISO 时间（与 spike 的记录格式一致）。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def state_path(data_dir: Path) -> Path:
    """install_state.json 路径。"""
    return Path(data_dir) / STATE_FILENAME


def load_state(path: Path) -> dict[str, Any]:
    """读取状态；缺失或坏掉都当作空状态（不抛错、不伪造历史）。"""
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as handle:
            loaded = json.load(handle)
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def write_state(path: Path, state: dict[str, Any]) -> None:
    """原子写入状态文件，权限固定 0600。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=1)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def usable_version(value: Any) -> str:
    """过滤空值与占位 unknown。"""
    text = str(value or "").strip()
    return "" if not text or text == "unknown" else text


def snapshot_of(state: dict[str, Any]) -> dict[str, str] | None:
    """取旧记录的 {version, installed_at} 快照；缺一不可。"""
    old_version = usable_version(state.get("version"))
    old_installed = str(state.get("installed_at") or "").strip()
    if old_version and old_installed:
        return {"version": old_version, "installed_at": old_installed}
    return None


def base_state(appname: str, version: str, installed_at: str, data_dir: Path) -> dict[str, Any]:
    """新安装记录的最小字段集。

    0.1.4 起不再写入 spike/note（0.1.3 及更早 spike 包的遗留非平台字段；架构裁定清理）。
    """
    return {
        "appname": appname,
        "version": version,
        "installed_at": installed_at,
        "data_dir": str(data_dir),
    }


def harden_secret_files(data_dir: Path) -> list[str]:
    """把已存在的 secret 文件收紧为 0600（不读、不改内容），返回被收紧的文件名。"""
    hardened: list[str] = []
    for name in SECRET_FILENAMES:
        path = Path(data_dir) / name
        if not path.is_file():
            continue
        try:
            if (path.stat().st_mode & 0o777) == 0o600:
                continue
            os.chmod(path, 0o600)
            hardened.append(name)
        except OSError:
            continue
    return hardened


def install(
    data_dir: Path,
    version: str,
    *,
    appname: str = APPNAME,
    now: str | None = None,
) -> str:
    """安装回调的状态机。返回模式：fresh / repeat / upgrade / reinstall。"""
    data_dir = Path(data_dir)
    path = state_path(data_dir)
    stamp = now or now_iso()
    version = usable_version(version) or "unknown"

    state = load_state(path)
    old_version = usable_version(state.get("version"))

    if not state:
        state = base_state(appname, version, stamp, data_dir)
        mode = MODE_FRESH
    elif old_version == version and "uninstalled_at" not in state:
        # 同一活动安装的重复回调：不能覆盖快照，也不能重置 installed_at。
        state.update(
            base_state(appname, version, str(state.get("installed_at") or stamp), data_dir)
        )
        for field in LEGACY_FIELDS:
            state.pop(field, None)
        mode = MODE_REPEAT
    else:
        snapshot = snapshot_of(state)
        state = base_state(appname, version, stamp, data_dir)
        if snapshot:
            state["previous_install"] = snapshot
        mode = MODE_REINSTALL if old_version == version else MODE_UPGRADE

    write_state(path, state)
    harden_secret_files(data_dir)
    return mode


def upgrade(
    data_dir: Path,
    version: str,
    *,
    appname: str = APPNAME,
    now: str | None = None,
) -> str:
    """升级回调的状态机。返回模式。"""
    data_dir = Path(data_dir)
    path = state_path(data_dir)
    stamp = now or now_iso()
    version = usable_version(version) or "unknown"

    state = load_state(path)
    if not state:
        # 没有安装记录：绝不凭空造 installed_at / upgraded_from。
        return MODE_NO_STATE

    old_version = usable_version(state.get("version"))
    old_installed = str(state.get("installed_at") or "").strip()

    snapshot = state.get("previous_install")
    if not isinstance(snapshot, dict):
        snapshot = None
    snap_version = usable_version(snapshot.get("version")) if snapshot else ""
    snap_installed = str(snapshot.get("installed_at") or "").strip() if snapshot else ""

    if snap_version and snap_installed:
        state.update({"appname": appname, "version": version, "data_dir": str(data_dir)})
        # 0.1.4 起清理 spike 包的遗留非平台字段（架构裁定；平台不读它，仅保持干净）。
        state.pop("spike", None)
        state.pop("note", None)
        if snap_version != version:
            state["installed_at"] = snap_installed
            state["upgraded_from"] = snap_version
            state["upgraded_at"] = stamp
            result = MODE_UPGRADE
        else:
            # 同版本快照 = 卸载后重装，不算升级。
            state["installed_at"] = old_installed or stamp
            for field in UPGRADE_FIELDS:
                state.pop(field, None)
            result = MODE_REINSTALL
        state.pop("previous_install", None)
        state.pop("uninstalled_at", None)
        for field in LEGACY_FIELDS:
            state.pop(field, None)
    elif old_version == version and state.get("upgraded_from") and "uninstalled_at" not in state:
        # 升级成功后的幂等重放：保持 upgraded_at 稳定。
        state.update({"appname": appname, "data_dir": str(data_dir)})
        for field in LEGACY_FIELDS:
            state.pop(field, None)
        result = MODE_IDEMPOTENT
    elif old_version and old_version != version and old_installed:
        # upgrade 先于 install：从旧记录收敛，后续 install 只是幂等重放。
        state.update({"appname": appname, "version": version, "data_dir": str(data_dir)})
        state["installed_at"] = old_installed
        state["upgraded_from"] = old_version
        state["upgraded_at"] = stamp
        state.pop("previous_install", None)
        state.pop("uninstalled_at", None)
        for field in LEGACY_FIELDS:
            state.pop(field, None)
        result = MODE_UPGRADE_BEFORE_INSTALL
    else:
        # 同版本无快照，或状态不完整：什么都不加，也不清真实的卸载标记。
        state.update({"appname": appname, "data_dir": str(data_dir)})
        for field in LEGACY_FIELDS:
            state.pop(field, None)
        result = MODE_NOOP

    write_state(path, state)
    return result


def uninstall(data_dir: Path, *, now: str | None = None) -> bool:
    """卸载回调：只写 uninstalled_at（保留首次值），保留全部历史。

    返回是否写了状态文件（没有安装记录时不创建）。
    """
    data_dir = Path(data_dir)
    path = state_path(data_dir)
    if not path.exists():
        return False
    state = load_state(path)
    if not state:
        return False
    stamp = now or now_iso()
    state.setdefault("uninstalled_at", stamp)
    write_state(path, state)
    return True


def upgraded_from(data_dir: Path) -> str:
    """读当前记录的 upgraded_from（只读，用于日志）。"""
    state = load_state(state_path(Path(data_dir)))
    return str(state.get("upgraded_from", "-"))


def append_log(data_dir: Path, line: str) -> None:
    """追加一行 lifecycle 日志（0600，绝不写密钥）。"""
    log_dir = Path(data_dir) / "logs"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        fd = os.open(log_dir / LOG_FILENAME, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def resolve_paths() -> tuple[Path, Path]:
    """从平台环境变量解析数据目录与应用目录。"""
    data = Path(
        os.environ.get("NARUTO_DATA_DIR")
        or os.environ.get("TRIM_PKGVAR")
        or f"/vol1/@appdata/{APPNAME}"
    )
    dest = Path(
        os.environ.get("NARUTO_APP_DEST")
        or os.environ.get("TRIM_APPDEST")
        or f"/vol1/@appcenter/{APPNAME}"
    )
    return data, dest


def read_version(dest: Path) -> str:
    """读包内 VERSION；读不到就记 unknown，不阻塞回调。"""
    try:
        value = (dest / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return "unknown"
    return usable_version(value) or "unknown"


def run(command: str, *, data_dir: Path, dest: Path, now: str | None = None) -> str:
    """执行一个生命周期命令并写 lifecycle 日志，返回结果模式。"""
    stamp = now or now_iso()
    version = read_version(dest)
    data_dir.mkdir(parents=True, exist_ok=True)

    if command == "install":
        mode = install(data_dir, version, now=stamp)
        append_log(data_dir, f"{stamp} install version={version} mode={mode}")
        return mode
    if command == "upgrade":
        mode = upgrade(data_dir, version, now=stamp)
        append_log(
            data_dir,
            f"{stamp} upgrade version={version} from={upgraded_from(data_dir)} mode={mode}",
        )
        return mode
    if command == "uninstall":
        uninstall(data_dir, now=stamp)
        append_log(data_dir, f"{stamp} uninstall (data retained)")
        return "uninstall"
    if command == "config":
        append_log(data_dir, f"{stamp} config_callback")
        return "config"
    raise ValueError(f"未知生命周期命令：{command}")


def main(argv: Sequence[str] | None = None) -> int:
    """`python -m naruto_fnos.shell.lifecycle <install|upgrade|uninstall|config>`。"""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("用法: lifecycle <install|upgrade|uninstall|config>", file=sys.stderr)
        return 2
    data_dir, dest = resolve_paths()
    try:
        run(args[0], data_dir=data_dir, dest=dest)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
