#!/usr/bin/env python3
"""阶段 5 真机验收采集器（只读）。

按 docs/stage5-acceptance-spec.md 的通用字段采集一份 run 证据骨架：
install_state 字段、端口监听、cron、root crontab 指纹、secret 元数据、日志尾部。

硬边界：
* 只读：不启停服务、不改 cron/settings/状态文件；
* 不读 initial_password.txt / auth.json 的**内容**，只 stat 元数据；
* 端口不写死：来源优先级 --port > settings.json > 包内 ui/config > manifest，
  并标记是否权威（只有前两者算运行时真值）；
* 默认只打印，加 --write --out 才落盘。

用法：
    python3 scripts/stage5_collect.py --run run7
    python3 scripts/stage5_collect.py --run run8 --write --out /vol1/work/stage5-evidence
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

APPNAME = "com.naruto.fnos"
CST = timezone(timedelta(hours=8))


def now_iso() -> str:
    return datetime.now(CST).isoformat(timespec="seconds")


def sh(cmd: list[str]) -> tuple[int, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, f"{type(exc).__name__}: {exc}"
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def resolve_port(
    data_dir: Path, app_dest: Path, override: int | None
) -> tuple[int | None, str, bool]:
    """端口来源优先级：--port > settings.json > 包内 ui/config > manifest。

    返回 (端口, 来源标签, 是否权威)。只有 --port / settings.json 算运行时真值；
    回落到包声明值时标记 False，避免复核者把它当成实际监听端口。
    """
    if override:
        return override, "--port", True

    settings = read_json(data_dir / "settings.json")
    value = settings.get("panel_port")
    if isinstance(value, int):
        return value, "settings.json", True

    for candidate in (app_dest / "ui" / "config", app_dest / "config"):
        cfg = read_json(candidate)
        port = cfg.get("port")
        if isinstance(port, int):
            return port, f"{candidate.name}(declared)", False
        if isinstance(port, str) and port.startswith("${"):
            return None, f"{candidate.name}(variable:{port})", False

    try:
        text = (app_dest / "manifest").read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    for line in text.splitlines():
        match = re.match(r"\s*service_port\s*=\s*(\d+)", line)
        if match:
            return int(match.group(1)), "manifest.service_port(declared)", False
    return None, "unknown", False


def stat_meta(path: Path) -> dict:
    """只返回元数据，绝不读取文件内容。"""
    try:
        st = path.stat()
    except OSError as exc:
        return {"exists": False, "error": type(exc).__name__}
    return {
        "exists": True,
        "mode": format(st.st_mode & 0o777, "04o"),
        "uid": st.st_uid,
        "gid": st.st_gid,
        "bytes": st.st_size,
        "mtime": datetime.fromtimestamp(st.st_mtime, CST).isoformat(timespec="seconds"),
        "ctime": datetime.fromtimestamp(st.st_ctime, CST).isoformat(timespec="seconds"),
    }


def tail(path: Path, lines: int = 20) -> list[str]:
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return content[-lines:]


def collect(data_dir: Path, app_dest: Path, run: str, port_override: int | None) -> dict:
    port, port_source, port_authoritative = resolve_port(data_dir, app_dest, port_override)

    record: dict = {
        "run": run,
        "collected_at": now_iso(),
        "collector": "test-engineer",
        "collector_note": "只读采集；secret 只记元数据，未读内容；未启停服务、未改 cron",
        "appname": APPNAME,
        "data_dir": str(data_dir),
        "port": port,
        "port_source": port_source,
        "port_authoritative": port_authoritative,
        "install_state": {},
        "listener": {},
        "cron": {},
        "root_crontab": {},
        "secrets": {},
        "logs": {},
        "verdict": "UNSET",
        "verdict_note": "由测试工程师复核后填写；本脚本只采集，不判定",
    }

    state = read_json(data_dir / "install_state.json")
    record["install_state"] = {
        key: state.get(key)
        for key in (
            "version",
            "installed_at",
            "upgraded_from",
            "upgraded_at",
            "previous_install",
            "uninstalled_at",
        )
    }

    _, all_listen = sh(["ss", "-ltn"])
    loopback_ports = sorted(
        {
            int(m.group(1))
            for line in all_listen.splitlines()
            for m in [re.search(r"127\.0\.0\.1:(\d+)\b", line)]
            if m
        }
    )
    if port:
        listening = any(re.search(rf":{port}\b", line) for line in all_listen.splitlines())
        _, detail = sh(["ss", "-ltnp"])
        ss_detail = next(
            (line.strip() for line in detail.splitlines() if re.search(rf":{port}\b", line)), None
        )
        record["listener"] = {
            "port": port,
            "listening": listening,
            "ss_detail": ss_detail,
            "observed_loopback_ports": loopback_ports,
        }
        if listening is False and port_authoritative is False:
            record["listener"]["warning"] = (
                "解析到的端口来自包声明而非运行时配置，且当前未监听；"
                "请用 --port 指定实际端口后重采，不要据此判 FAIL"
            )
    else:
        record["listener"] = {
            "port": None,
            "listening": None,
            "observed_loopback_ports": loopback_ports,
            "note": "端口未解析（无 settings.json 且包内无声明），请用 --port 指定实际监听端口",
        }

    _, out = sh(["crontab", "-u", "naruto", "-l"])
    marker_lines = [line for line in out.splitlines() if "# naruto-spike-scheduler" in line]
    record["cron"] = {"marker_count": len(marker_lines), "marker_lines": marker_lines}

    _, out = sh(["crontab", "-l"])
    lines = out.splitlines()
    digest = hashlib.sha256(("\n".join(lines) + ("\n" if lines else "")).encode()).hexdigest()
    record["root_crontab"] = {
        "lines": len(lines),
        "sha256": digest,
        "our_marker_count": sum(1 for line in lines if "# naruto-spike-scheduler" in line),
    }

    record["secrets"] = {
        name: stat_meta(data_dir / name) for name in ("initial_password.txt", "auth.json")
    }
    existing = [meta for meta in record["secrets"].values() if meta.get("exists")]
    record["secrets_all_0600"] = bool(existing) and all(
        meta.get("mode") == "0600" for meta in existing
    )
    record["data_dir_meta"] = stat_meta(data_dir)

    record["logs"] = {
        "lifecycle_tail": tail(data_dir / "logs" / "lifecycle.log", 20),
        "main_tail": tail(data_dir / "logs" / "main.log", 5),
        "heartbeat_tail": tail(data_dir / "logs" / "scheduler-heartbeat.log", 3),
    }

    try:
        record["deployed_version"] = (app_dest / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        record["deployed_version"] = None
    return record


def render_checks(record: dict) -> str:
    listener = record["listener"]
    lines = [
        f"run={record['run']} collected_at={record['collected_at']}",
        f"port={record['port']} source={record['port_source']} "
        f"authoritative={record['port_authoritative']}",
        "--- install_state ---",
    ]
    lines += [f"{key} = {value}" for key, value in record["install_state"].items()]
    lines += [
        "--- listener ---",
        f"listening = {listener.get('listening')}",
        f"observed_loopback_ports = {listener.get('observed_loopback_ports')}",
        f"ss_detail = {listener.get('ss_detail')}",
        *([f"warning = {listener['warning']}"] if listener.get("warning") else []),
        "--- cron (user naruto) ---",
        f"marker_count = {record['cron']['marker_count']}",
        "--- root crontab ---",
        f"lines = {record['root_crontab']['lines']} sha256 = {record['root_crontab']['sha256']} "
        f"our_markers = {record['root_crontab']['our_marker_count']}",
        "--- secrets (metadata only, content NOT read) ---",
    ]
    lines += [
        f"{name}: {json.dumps(meta, ensure_ascii=False)}"
        for name, meta in record["secrets"].items()
    ]
    lines += [
        f"secrets_all_0600 = {record['secrets_all_0600']}",
        "--- lifecycle.log tail ---",
        *record["logs"]["lifecycle_tail"],
        "--- main.log tail ---",
        *record["logs"]["main_tail"],
        "--- heartbeat tail ---",
        *record["logs"]["heartbeat_tail"],
        f"deployed_version = {record.get('deployed_version')}",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="阶段 5 只读证据采集")
    parser.add_argument("--run", required=True, help="run 编号，如 run7")
    parser.add_argument("--data-dir", default=f"/vol1/@appdata/{APPNAME}")
    parser.add_argument("--app-dest", default=f"/vol1/@appcenter/{APPNAME}")
    parser.add_argument("--port", type=int, default=None, help="覆盖端口（默认按来源链解析）")
    parser.add_argument("--out", default="", help="输出根目录；配合 --write 使用")
    parser.add_argument("--write", action="store_true", help="落盘写文件（默认只打印）")
    args = parser.parse_args(argv)

    record = collect(Path(args.data_dir), Path(args.app_dest), args.run, args.port)
    checks = render_checks(record)

    if not args.write:
        print(checks)
        print("\nDRY-RUN: 未写任何文件（加 --write --out 才落盘）")
        return 0

    if not args.out:
        print("ERROR: --write 需要 --out <目录>", file=sys.stderr)
        return 2
    target = Path(args.out) / args.run
    target.mkdir(parents=True, exist_ok=True)
    (target / "record.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (target / "host-checks.txt").write_text(checks + "\n", encoding="utf-8")
    for name in ("record.json", "host-checks.txt"):
        (target / name).chmod(0o644)
    print(f"WROTE {target}/record.json, {target}/host-checks.txt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
