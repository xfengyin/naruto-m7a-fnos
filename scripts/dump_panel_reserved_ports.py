#!/usr/bin/env python3
"""把服务端权威的端口清单导出成前端测试夹具，杜绝手抄漂移。

前端 `panel/dev/ports_test.mjs` 不再自己维护保留端口列表，而是读本脚本生成的
`panel/dev/reserved_ports.generated.json`；CI 里由负控脚本比对两边是否一致。

用法：
    python3 scripts/dump_panel_reserved_ports.py            # 写文件
    python3 scripts/dump_panel_reserved_ports.py --check    # 只比对，不一致退出 1
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "panel" / "dev" / "reserved_ports.generated.json"


def payload() -> dict[str, Any]:
    sys.path.insert(0, str(ROOT / "src"))
    from naruto_fnos import config

    return {
        "_comment": "由 scripts/dump_panel_reserved_ports.py 生成，勿手改；CI 会校验同步",
        "default_port": config.DEFAULT_PORT,
        "min_port": config.MIN_PORT,
        "max_port": config.MAX_PORT,
        "reserved_ports": sorted(config.RESERVED_PORTS),
    }


def render(data: dict[str, object]) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="导出前端端口夹具")
    parser.add_argument("--check", action="store_true", help="只校验不写")
    args = parser.parse_args(argv)

    text = render(payload())
    if args.check:
        try:
            current = FIXTURE.read_text(encoding="utf-8")
        except OSError:
            print(f"FIXTURE-MISSING: {FIXTURE}")
            return 1
        if current != text:
            print("FIXTURE-STALE: 前端夹具与服务端清单不一致，请重跑本脚本")
            return 1
        print("FIXTURE-OK: 前端夹具与服务端一致")
        return 0

    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    FIXTURE.write_text(text, encoding="utf-8")
    FIXTURE.chmod(0o644)
    count = len(payload()["reserved_ports"])
    print(f"WROTE {FIXTURE} ({count} ports)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
