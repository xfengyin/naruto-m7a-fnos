#!/usr/bin/env python3
"""QR 生产者接线自检（0.1.5 对偶门禁）：二维码必须真实存在注入调用点，且不落盘。

为什么需要这条（2026-12-16 真机事故）：
  0.1.4 的 QrTracker 只有状态机（refresh/snapshot/release），`set_image()` 零调用——
  点「获取二维码」返回 200 pending_scan 但 `/api/qr/image` 恒 409，码永远出不了图，
  用户看到的就是「点扫码没反应」。CI 当时看不出来（状态机单测全绿）。

判据（全部静态扫描，防「壳子又在但没人接线」）：
  1. `src/` 里**必须存在** `set_image(` 调用点（真实二维码注入，driver/start.py 的产码器）；
  2. 产码器必须被接线：`build_app` 在驱动可用时挂 `qr_manager`，
     `server.py` 的心跳/换码路径**调用** `qr_manager.sync(...)`；
  3. 二维码**不得落盘**：`src/` 不得出现 `qrcode_login` 等文件写入痕迹，
     码只经内存 `set_image` 注入（取证红线）。

用法：
    python3 scripts/check_qr_producer.py [--repo PATH]
    python3 scripts/check_qr_producer.py --self-test   （对偶自证：坏树必红）
退出码：0 通过 / 1 有不符合 / 2 自身错误（SELF-ERROR，不冒充通过）
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

CODE_DIR = Path("src/naruto_fnos")


def scan_repo(repo: Path) -> list[str]:
    problems: list[str] = []
    src = repo / CODE_DIR
    if not src.is_dir():
        return ["仓库缺少 src/naruto_fnos（SELF-ERROR 前置）"]

    set_image_calls = 0
    qr_manager_wired = 0
    disk_write_hits: list[str] = []
    all_text = ""
    for path in sorted(src.rglob("*.py")):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        all_text += text + "\n"
        rel = path.relative_to(repo)
        if re.search(r"\.set_image\(", text):
            set_image_calls += len(re.findall(r"\.set_image\(", text))
        if "qr_manager" in text and ("sync(" in text or "build_app" in text):
            qr_manager_wired += 1
        if "qrcode_login" in text or "qrcode.png" in text:
            disk_write_hits.append(str(rel))

    if set_image_calls == 0:
        problems.append(
            "src 里没有 set_image( 调用点——二维码永远注入不了，点扫码必然无反应（0.1.4 事故）"
        )
    if qr_manager_wired == 0:
        problems.append("qr_manager 未接线：build_app/心跳/换码路径没有调用 sync(，产码器是死代码")
    if disk_write_hits:
        problems.append(
            f"src 里出现二维码落盘痕迹（红线：码只存内存）：{', '.join(disk_write_hits)}"
        )
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="QR 生产者接线自检")
    parser.add_argument("--repo", default=".", help="仓库根目录")
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="对偶自证：用含 set_image 的坏树（去掉调用点）断言必红",
    )
    args = parser.parse_args(argv)
    repo = Path(args.repo).resolve()

    if args.self_test:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad = root / CODE_DIR
            bad.mkdir(parents=True)
            (bad / "qr.py").write_text(
                "# 坏树：只有状态机，没有 set_image 调用点\n", encoding="utf-8"
            )
            (bad / "server.py").write_text("# 坏树：没有 qr_manager 接线\n", encoding="utf-8")
            problems = scan_repo(root)
            if not problems:
                print("QR-PRODUCER: SELF-ERROR 坏树未被检出（对偶自证失败）")
                return 2
            for item in problems:
                print(f"QR-PRODUCER: FINDING {item}")
            print("QR-PRODUCER: SELF-TEST PASS（坏树必红）")
            return 0

    problems = scan_repo(repo)
    for item in problems:
        print(f"QR-PRODUCER: FINDING {item}")
    if problems:
        print("QR-PRODUCER: FAIL")
        return 1
    print("QR-PRODUCER: PASS（set_image 调用点存在、qr_manager 已接线、码不落盘）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
