#!/usr/bin/env python3
"""面板前端静态检查。

当前面板尚未实现（#12 落地），本脚本对空目录是**诚实的空跑**：
打印 PANEL-ASSETS: 0 并按约定成功退出，不会假装检查过什么。
面板资产出现后自动开始检查，规则见 RULES。

用法：
    python scripts/check_panel_static.py              # 检查仓库内 panel/
    python scripts/check_panel_static.py --root DIR   # 检查指定目录（负控用）
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from panel_rules import iter_assets, scan_line  # noqa: E402  共享规则，避免两处漂移

DEFAULT_ROOT = Path(__file__).resolve().parent.parent / "panel"
SUFFIXES = {".html", ".htm", ".js", ".mjs", ".css", ".svg"}

# 本地开发工具目录不进发布界面：dev/ 下的 mock 服务本来就要绑本机端口，
# 按「发布界面不得写死端口」的规则去查它属于误报。跳过但要打印出来，不能静默。
EXCLUDED_DIRS = {"dev", "node_modules", "vendor"}

# 规则 1：不得把「主机:端口」写死在前端 —— 端口是用户可配置项，
# 写死会导致用户改端口后界面仍打旧地址（远程经 FNOS 反代时也会错）。
HARDCODED_ORIGIN = re.compile(
    r"(?:https?://)?(?:127\.0\.0\.1|localhost|0\.0\.0\.0)(?::(\d{2,5}))", re.IGNORECASE
)


def check_file(path: Path) -> list[str]:
    """对单个文件跑规则，返回问题列表。"""
    findings: list[str] = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return [f"{path}: 读取失败（{type(exc).__name__}）"]
    for lineno, line in enumerate(text.splitlines(), start=1):
        if HARDCODED_ORIGIN.search(line):
            findings.append(f"{path}:{lineno}: 写死了主机与端口，端口必须由服务端配置提供")
        findings.extend(scan_line(path, lineno, line))  # 裸端口 / 端口赋值 / 敏感物实值
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="面板前端静态检查")
    parser.add_argument("--root", default=str(DEFAULT_ROOT), help="面板目录")
    args = parser.parse_args(argv)

    root = Path(args.root)
    assets, skipped = iter_assets(root)
    print(f"PANEL-ROOT: {root}")
    print(f"PANEL-ASSETS: {len(assets)}")
    for skipped_asset in skipped:
        print(f"PANEL-SKIP-ASSET: {skipped_asset}（开发工具目录，不参与发布界面检查）")

    if not assets:
        if root.is_dir():
            print("PANEL-FAIL: 面板目录存在但发布资产为 0（资产被移动/删除，或打包漏文件）")
            return 1
        print("PANEL-SKIP: 面板目录不存在，本检查不适用（纯后端变更）")
        return 0

    findings: list[str] = []
    for path in assets:
        findings.extend(check_file(path))

    for finding in findings:
        print(f"PANEL-FINDING: {finding}")
    if findings:
        print(f"PANEL-FAIL: {len(findings)} 处问题")
        return 1
    print(f"PANEL-PASS: {len(assets)} 个文件通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
