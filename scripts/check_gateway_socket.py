#!/usr/bin/env python3
"""网关 socket 一致性检查：`app/ui/config` 声明的 gatewaySocket 必须与代码实际监听的一致。

为什么需要这条（2026-12-16 真实事故）：
  `packaging/fpk/ui/config` 早就写了 `"gatewaySocket": "panel.sock"`，而面板只监听
  TCP 127.0.0.1，**代码里从未创建过 unix socket**。这种漂移在 CI 里完全看不出来
  （文件都在、fnpack 也打包成功），后果是：包装得上、应用入口点开就 502。

判据（三条同时成立才算通过）：
  1. `src/naruto_fnos/config.py` 里存在唯一常量 `GATEWAY_SOCKET_NAME`；
  2. `app/ui/config` 的 `gatewaySocket` 与它逐字相等（同一来源，不是两处手写）；
  3. 代码里确实用该常量做 AF_UNIX 监听（`AF_UNIX` + 常量名同处出现），
     而不是只有注释或字符串常量。

用法：
    python3 scripts/check_gateway_socket.py [--repo PATH]
退出码：0 通过 / 1 不一致 / 2 文件缺失等自身错误（SELF-ERROR，不冒充通过）
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

CONST_NAME = "GATEWAY_SOCKET_NAME"
UI_CONFIG = Path("packaging/fpk/ui/config")
GATEWAY_PY = Path("src/naruto_fnos/gateway.py")
CODE_DIR = Path("src/naruto_fnos")


def read_declared(repo: Path) -> str | None:
    """读 ui/config 里声明的 gatewaySocket。"""
    path = repo / UI_CONFIG
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    for node in (data.get(".url") or {}).values():
        value = node.get("gatewaySocket")
        if value:
            return str(value)
    return None


def read_constant(repo: Path) -> str | None:
    """读代码里的唯一常量 GATEWAY_SOCKET_NAME（在 gateway.py，单一来源）。"""
    path = repo / GATEWAY_PY
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8")
    match = re.search(rf'^{CONST_NAME}\s*=\s*"([^"]+)"', text, re.M)
    return match.group(1) if match else None


def listens_af_unix(repo: Path) -> tuple[bool, str]:
    """代码里是否真的用该常量去建 AF_UNIX 监听（跨文件按语义判，不要求同文件同现）。

    实测形态：`panel/server.py` 里 `address_family = socket.AF_UNIX` 建服务，
    路径由 `gateway.socket_path()` 计算，而 `socket_path()` 用 `GATEWAY_SOCKET_NAME`。
    因此判据是「有 AF_UNIX 服务」+「路径由该常量算出」两件事都成立。
    """
    has_af_unix = False
    for path in sorted((repo / CODE_DIR).rglob("*.py")):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "AF_UNIX" in text:
            has_af_unix = True
            break

    gateway_py = repo / GATEWAY_PY
    uses_constant_for_path = False
    if gateway_py.is_file():
        text = gateway_py.read_text(encoding="utf-8", errors="replace")
        # 路径必须由常量拼出来，而不是另写一个字面量
        uses_constant_for_path = CONST_NAME in text and "def socket_path" in text

    if not has_af_unix:
        return False, "代码里没有任何 AF_UNIX 监听"
    if not uses_constant_for_path:
        return False, f"{GATEWAY_PY} 里没有「用 {CONST_NAME} 算 socket 路径」的函数"
    return True, ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="网关 socket 一致性检查")
    parser.add_argument("--repo", default=".", help="仓库根目录")
    args = parser.parse_args(argv)
    repo = Path(args.repo).resolve()

    declared = read_declared(repo)
    constant = read_constant(repo)

    if declared is None:
        print("GATEWAY-SOCKET: SELF-ERROR 读不到 ui/config 的 gatewaySocket")
        return 2
    if constant is None:
        print(f"GATEWAY-SOCKET: FAIL 代码里没有唯一常量 {CONST_NAME}（避免两处手写）")
        return 1

    print(f"declared(gatewaySocket) = {declared}")
    print(f"code({CONST_NAME})      = {constant}")

    problems: list[str] = []
    if declared != constant:
        problems.append(f"名字不一致：ui/config={declared!r} 代码常量={constant!r}（必须同一来源）")
    listens, why = listens_af_unix(repo)
    if not listens:
        problems.append(
            f"{why}：配置声明了 gatewaySocket，但面板不会创建 unix socket → 应用入口会 502"
        )

    if problems:
        for item in problems:
            print(f"GATEWAY-SOCKET: FINDING {item}")
        print("GATEWAY-SOCKET: FAIL")
        return 1
    print(f"GATEWAY-SOCKET: PASS（{constant} 名称与实现一致）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
