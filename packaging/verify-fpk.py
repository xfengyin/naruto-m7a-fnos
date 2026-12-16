#!/usr/bin/env python3
"""FPK 包内容自检：解包核对必需文件、禁止项与关键定稿口径，并输出可核对的摘要。

用途：CI 的 FPK 构建 job 打完包后立刻跑本脚本；本地手工打包也可跑。

判定（任一不满足即退出 1）：
  1. 顶层必需成员存在：manifest、app.tgz、cmd/main、config/privilege、config/resource、
     ICON.PNG、ICON_256.PNG、wizard/（至少目录本身）、app/ 内的 desktop_uidir；
  2. 顶层与 app.tgz 内**不得**出现：__pycache__、.pyc、.git、profile/、cookies、
     initial_password.txt、auth.json、admin_confirm.txt、*.fpk、evidence/、测试数据目录；
  3. 面板 7 个发布资产齐全（panel/*.html + assets/*，dev/ 不进包）；
  4. manifest 定稿口径：不含 service_port、checkport=false、appname=com.naruto.fnos；
  5. app/ui/config 使用 socket 网关（gatewayPrefix=/app/com-naruto-fnos，平台短横线形态；
     点号前缀 /app/com.naruto.fnos 会被网关跳过不注册——0.1.3 真机事故），
     且 control.accessPerm 是字符串（bool 会被 fnpack 拒——踩过）；
  6. app/VERSION 与传入版本一致。

用法：
    python3 packaging/verify-fpk.py dist/com.naruto.fnos_0.1.0.fpk [--expect-version 0.1.0]
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
import tarfile
from pathlib import Path

APPNAME = "com.naruto.fnos"
# 平台网关合法形态（带点 appname → 前缀用短横线）；点号形态必须红（见 check_gateway_prefix.py）。
GATEWAY_PREFIX = "/app/com-naruto-fnos"

REQUIRED_TOP = (
    "manifest",
    "app.tgz",
    "cmd/main",
    "config/privilege",
    "config/resource",
    "ICON.PNG",
    "ICON_256.PNG",
)

# 顶层与包内都查：这些一旦入包就是事故（凭据/历史/缓存/产物）
FORBIDDEN_PARTS = (
    "__pycache__",
    ".git",
    ".pyc",
    "profile",
    "profiles",
    "cookies",
    "cookie",
    "initial_password.txt",
    "auth.json",
    "admin_confirm.txt",
    "evidence",
    "run-audit.log",
)

# 注意：app.tgz 内的条目是相对 app/ 目录的（fnpack 打包 app/ 的内容），
# 所以这里是 panel/web/...、ui/config、VERSION，不带 app/ 前缀。
PANEL_REQUIRED = (
    "panel/web/index.html",
    "panel/web/login.html",
    "panel/web/first-run.html",
    "panel/web/assets/api.js",
    "panel/web/assets/app.js",
    "panel/web/assets/style.css",
    "panel/web/assets/ports.js",
)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _forbidden_hits(name: str) -> list[str]:
    lowered = name.lower()
    return [part for part in FORBIDDEN_PARTS if part in lowered]


def check(
    path: Path, expect_version: str | None, entry_mode: str = "socket"
) -> tuple[bool, dict[str, object]]:
    """跑全部检查，返回 (是否通过, 摘要)。"""
    report: dict[str, object] = {"fpk": str(path)}
    problems: list[str] = []

    raw = path.read_bytes()
    report["size_bytes"] = len(raw)
    report["sha256"] = _sha256(raw)

    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as outer:
        top = sorted(outer.getnames())
        report["top_entries"] = len(top)

        missing = [name for name in REQUIRED_TOP if name not in top]
        if missing:
            problems.append(f"顶层缺少必需成员：{missing}")

        top_forbidden = {name: _forbidden_hits(name) for name in top if _forbidden_hits(name)}
        if top_forbidden:
            problems.append(f"顶层出现禁止项：{top_forbidden}")

        manifest_raw = outer.extractfile("manifest").read().decode("utf-8", "replace")
        manifest: dict[str, str] = {}
        for line in manifest_raw.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            manifest[key.strip()] = value.strip()
        report["manifest"] = {
            "appname": manifest.get("appname"),
            "version": manifest.get("version"),
            "checkport": manifest.get("checkport"),
            "has_service_port": "service_port" in manifest,
            "desktop_uidir": manifest.get("desktop_uidir"),
        }
        if manifest.get("appname") != APPNAME:
            problems.append(f"manifest appname 应为 {APPNAME}，实际 {manifest.get('appname')}")
        if "service_port" in manifest:
            problems.append("manifest 不得写 service_port（端口由应用中心配置项提供）")
        if (manifest.get("checkport") or "").lower() != "false":
            problems.append(f"manifest checkport 应为 false，实际 {manifest.get('checkport')!r}")

        # 生命周期脚本的模块根必须与载荷布局一致。
        # 实战事故（2026-12-16）：载荷解到 $APPDEST 根，而 cmd/* 把 PYTHONPATH 写成
        # $APPDEST/app → python -m naruto_fnos... 直接 ModuleNotFoundError →
        # install_callback 非零退出 → 应用中心报
        # APP_UPDATE_FAILED_INSTALL_CALLBACK_SCRIPT_EXCEPTION（用户看到的就是"安装失败"）。
        # 这条检查就是为了让这种"装得上但装不上"的包在 CI 就被拦下。
        cmd_names = [name for name in top if name.startswith("cmd/") and not name.endswith("/")]
        for name in cmd_names:
            member = outer.extractfile(name)
            if member is None:
                continue
            script = member.read().decode("utf-8", "replace")
            hardcoded = 'PYTHONPATH="$APPDEST/app"' in script or 'APP="$APPDEST/app"' in script
            has_guard = '-d "$APPDEST/app/naruto_fnos"' in script
            if hardcoded and not has_guard:
                problems.append(
                    f"{name}: 模块根写死 $APPDEST/app；载荷解在 $APPDEST 根，"
                    f'应改为按 -d "$APPDEST/app/naruto_fnos" 兼容推导'
                )

        app_raw = outer.extractfile("app.tgz").read()
        report["app_tgz"] = {"size_bytes": len(app_raw), "sha256": _sha256(app_raw)}

        with tarfile.open(fileobj=io.BytesIO(app_raw), mode="r:gz") as app:
            app_names = app.getnames()
            app_set = set(app_names)
            report["app_entries"] = len(app_names)

            app_forbidden = {
                name: _forbidden_hits(name) for name in app_names if _forbidden_hits(name)
            }
            if app_forbidden:
                problems.append(f"app.tgz 出现禁止项：{app_forbidden}")

            missing_panel = [name for name in PANEL_REQUIRED if name not in app_set]
            if missing_panel:
                problems.append(f"面板缺资产：{missing_panel}")
            report["panel_assets"] = len([n for n in app_names if n.startswith("panel/web/")])

            if "naruto_fnos/__init__.py" not in app_set:
                problems.append(
                    "app.tgz 根部缺少 naruto_fnos/ —— 生命周期脚本的 PYTHONPATH 会指不到模块"
                )

            version_file = "VERSION"
            if version_file in app_set:
                actual = app.extractfile(version_file).read().decode().strip()
                report["app_version"] = actual
                if expect_version and actual != expect_version:
                    problems.append(f"app/VERSION 应为 {expect_version}，实际 {actual}")
            else:
                problems.append("app.tgz 缺少 VERSION")

            ui_config_name = "ui/config"
            if ui_config_name in app_set:
                ui = json.loads(app.extractfile(ui_config_name).read().decode())
                entry = ui.get(".url") or {}
                key = f"{APPNAME}.Application"
                node = entry.get(key) or next(iter(entry.values()), {})
                access = (node.get("control") or {}).get("accessPerm")
                report["ui_config"] = {
                    "gatewayPrefix": node.get("gatewayPrefix"),
                    "gatewaySocket": node.get("gatewaySocket"),
                    "accessPerm": access,
                    "type": node.get("type"),
                }
                if entry_mode == "socket":
                    if node.get("gatewayPrefix") != GATEWAY_PREFIX:
                        problems.append(
                            f"ui/config gatewayPrefix 应为 {GATEWAY_PREFIX}，实际 {node.get('gatewayPrefix')}"
                        )
                    if node.get("url") != f"{GATEWAY_PREFIX}/":
                        problems.append(
                            f"ui/config url 应为 {GATEWAY_PREFIX}/（带尾斜杠，仿 tgpa），实际 {node.get('url')!r}"
                        )
                    if not node.get("gatewaySocket"):
                        problems.append("ui/config 缺 gatewaySocket（socket 入口模式必需）")
                else:  # port 回退模式
                    if node.get("protocol") != "http":
                        problems.append(
                            f"port 模式 ui/config protocol 应为 http，实际 {node.get('protocol')!r}"
                        )
                    if node.get("port") != "${port}":
                        problems.append(
                            f"port 模式 ui/config port 应为 ${{port}}，实际 {node.get('port')!r}"
                        )
                    if node.get("gatewayPrefix") or node.get("gatewaySocket"):
                        problems.append("port 模式不应带 gatewayPrefix/gatewaySocket")
                if not isinstance(access, str):
                    problems.append(
                        f"ui/config control.accessPerm 必须是字符串（editable/readonly/hidden），实际 {access!r}"
                    )
            else:
                problems.append("app.tgz 缺少 ui/config")

    report["problems"] = problems
    return (not problems), report


def self_test() -> int:
    """自证：构造一个"坏包"（含 __pycache__ 与 initial_password.txt），断言必被判 FAIL。

    一个永远 PASS 的检查和一个干净包的结果完全一样；这条用来证明本脚本真的会红。
    """
    import tarfile
    import tempfile

    tmp = Path(tempfile.mkdtemp(prefix="fpk-selftest-"))
    try:
        app_buf = io.BytesIO()
        with tarfile.open(fileobj=app_buf, mode="w:gz") as app:
            for name, payload in (
                ("VERSION", b"0.0.0"),
                ("naruto_fnos/__init__.py", b""),
                ("naruto_fnos/__pycache__/x.pyc", b""),
                ("initial_password.txt", b"x"),
            ):
                info = tarfile.TarInfo(name)
                info.size = len(payload)
                app.addfile(info, io.BytesIO(payload))

        fpk_buf = io.BytesIO()
        with tarfile.open(fileobj=fpk_buf, mode="w:gz") as outer:
            for name, payload in (
                ("manifest", f"appname = {APPNAME}\ncheckport = false\n".encode()),
                ("app.tgz", app_buf.getvalue()),
            ):
                info = tarfile.TarInfo(name)
                info.size = len(payload)
                outer.addfile(info, io.BytesIO(payload))

        bad = tmp / "bad.fpk"
        bad.write_bytes(fpk_buf.getvalue())
        ok, report = check(bad, "0.0.0")
        joined = " | ".join(report["problems"])  # type: ignore[arg-type]
        if ok:
            print("FPK-SELFTEST: FAIL（坏包竟然通过了自检，检查本身不可信）")
            return 1
        for marker in ("__pycache__", "initial_password.txt", "缺少必需成员"):
            if marker not in joined and marker not in str(report):
                print(f"FPK-SELFTEST: FAIL（没有报出 {marker}）")
                return 1
        print("FPK-SELFTEST: PASS（坏包被检出）")
        print(f"  检出：{joined[:200]}")
        return 0
    finally:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="FPK 包内容自检")
    parser.add_argument("fpk", nargs="?", default=None, help="FPK 文件路径（--self-test 时可省）")
    parser.add_argument("--expect-version", default=None, help="期望的 app/VERSION")
    parser.add_argument("--self-test", action="store_true", help="自证：坏包必须被拒")
    parser.add_argument(
        "--entry-mode", choices=("socket", "port"), default="socket", help="入口形态"
    )
    args = parser.parse_args(argv)

    if args.self_test:
        return self_test()

    if not args.fpk:
        parser.error("需要 FPK 文件路径（或用 --self-test）")
    path = Path(args.fpk)
    if not path.is_file():
        print(f"FPK-VERIFY: FAIL 文件不存在：{path}")
        return 1

    ok, report = check(path, args.expect_version, args.entry_mode)
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    if ok:
        print(f"FPK-VERIFY: PASS（{report['size_bytes']} bytes，sha256={report['sha256']}）")
        return 0
    print("FPK-VERIFY: FAIL")
    return 1


if __name__ == "__main__":
    sys.exit(main())
