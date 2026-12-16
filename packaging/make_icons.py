#!/usr/bin/env python3
"""生成 FPK 必需的占位图标（ICON.PNG 64x64、ICON_256.PNG 256x256）。

为什么用脚本而不是提交两个二进制：图标应当可复现、可 diff 地生成，
且**目前是占位图**（不是设计稿），不应伪装成成品资源。设计稿到位后
直接覆盖同名文件即可，构建脚本不区分来源。

只依赖标准库（zlib + struct 手写 PNG），不引入 Pillow。

用法：
    python3 packaging/make_icons.py [输出目录，默认 packaging/fpk]
"""

from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path

DEFAULT_OUT = Path(__file__).resolve().parent / "fpk"

# 配色：深蓝底 + 橙色主色（与面板强调色一致），避免使用任何游戏官方素材/角色形象。
BG = (26, 32, 44)  # #1A202C
FG = (249, 115, 22)  # #F97316
WHITE = (245, 245, 245)


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + tag
        + data
        + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    )


def write_png(path: Path, size: int) -> None:
    """画一个简单的几何标记：圆角底 + 中央「领取」意象的三段横条。"""
    rows: list[bytes] = []
    cx = cy = (size - 1) / 2
    radius = size * 0.46
    ring_inner = size * 0.40

    for y in range(size):
        row = bytearray()
        for x in range(size):
            dx, dy = x - cx, y - cy
            dist = (dx * dx + dy * dy) ** 0.5
            if dist > radius:
                pixel = BG  # 圆圈外：底色
            elif dist > ring_inner:
                pixel = FG  # 圆环：橙
            else:
                # 圆内：三条白色横条（“领取”意象），条间留空
                bar = size * 0.085
                span = size * 0.20
                if abs(x - cx) <= span and (
                    abs(y - cy) <= bar / 2
                    or abs(y - (cy - size * 0.20)) <= bar / 2
                    or abs(y - (cy + size * 0.20)) <= bar / 2
                ):
                    pixel = WHITE
                else:
                    pixel = BG
            row.extend(pixel)
        rows.append(bytes(row))

    raw = b"".join(b"\x00" + row for row in rows)
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)  # 8bit truecolor
    png = b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr)
    png += _png_chunk(b"IDAT", zlib.compress(raw, 9)) + _png_chunk(b"IEND", b"")
    path.write_bytes(png)


def main(argv: list[str] | None = None) -> int:
    """生成两档图标；已存在且非强制时跳过，避免覆盖设计稿。"""
    args = sys.argv[1:] if argv is None else argv
    out = Path(args[0]) if args else DEFAULT_OUT
    force = "--force" in args
    out.mkdir(parents=True, exist_ok=True)

    for name, size in (("ICON.PNG", 64), ("ICON_256.PNG", 256)):
        target = out / name
        if target.exists() and not force:
            print(f"SKIP {target}（已存在；要重新生占位图加 --force）")
            continue
        write_png(target, size)
        print(f"WROTE {target} ({size}x{size}, {target.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
