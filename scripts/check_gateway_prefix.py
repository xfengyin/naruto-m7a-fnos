#!/usr/bin/env python3
"""网关前缀自检：应用必须自己服务 `/app/<appname>` 路径（平台网关**不剥前缀**）。

2026-12-16 实测背景（用已装应用直连 socket 判定平台约定）：
  ClaudeCode  / => 404、/app/ClaudeCode/ => 200
  meowtv      / => 404、/app/meowtv/ => 200
  fnmedia-ext / => 301、/app/fnmedia-ext/ => 200
⇒ 网关把 `/app/<name>` 原样透传，应用自己不处理前缀就会 404/白屏。

**平台前缀形态（2026-12-16 真机事故）**：网关 `/app/` 路径对带点 appname 一律用**短横线**
（tgpa: `com.tencent.tgpa.turborxnas` → `/app/com-tencent-tgpa-turborxnas`；cn.scnet.client →
`/app/cn-scnet-client`）。用点号前缀的 socket 应用会被 trim_http_cgi 跳过不注册
（info.log: `app name [...] has socket prefix [...] but it is not valid`），门户点开即网关 404。
架构裁定：统一只认短横线、不保留点号兼容。因此本脚本断言：
  - 静态：`gateway.GATEWAY_PREFIX` 必须是平台短横线形态（点号必红）；
           `packaging/fpk/ui/config` 的 gatewayPrefix/url 与它一致（url 带尾斜杠）；
  - 运行：短横线前缀（主）与不带前缀都要能服务；点号前缀必须 404（不留双前缀攻击面）。

本脚本对**运行中的面板**（unix socket 优先）做对偶检查：
  1. `/` 与短横线前缀的 `/` 都必须 200（前缀被归一化）；
  2. 两条路径的 `/api/config` 都必须 200，且 `base_path` 都是短横线 `GATEWAY_PREFIX`；
  3. 带前缀的静态资源（index.html / assets/app.js）必须 200；
  4. 带前缀的写请求**缺 CSRF 头**必须 403 `missing_request_header`
     —— 防止「顺手放宽认证」来让前缀检查通过；
  5. 精确无尾斜杠入口必须 301 补斜杠（相对资源基准，0.1.3 Not Found 的另一半）；
  6. 点号前缀必须 404（不保留双前缀攻击面）。

用法：
    python3 scripts/check_gateway_prefix.py --socket /path/to/panel.sock
    python3 scripts/check_gateway_prefix.py --tcp 127.0.0.1:18765
    python3 scripts/check_gateway_prefix.py --self-start   （CI 用）
退出码：0 全过 / 1 有不符合 / 2 自检自身不可用（SELF-ERROR，不冒充通过）
"""

from __future__ import annotations

import argparse
import http.client
import json
import socket
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from naruto_fnos import gateway  # noqa: E402

PREFIX = gateway.GATEWAY_PREFIX
DOT_PREFIX = "/app/com.naruto.fnos"  # 0.1.3 及更早的点号形态：必须 404
UI_CONFIG = ROOT / "packaging" / "fpk" / "ui" / "config"
PLATFORM_HYPHEN_PREFIX = "/app/com-naruto-fnos"


def _unix_conn(path: str) -> http.client.HTTPConnection:
    """连 unix socket 的 HTTPConnection。"""
    conn = http.client.HTTPConnection("localhost")
    conn.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    conn.sock.settimeout(5)
    conn.sock.connect(path)
    return conn


def _tcp_conn(addr: str) -> http.client.HTTPConnection:
    host, _, port = addr.partition(":")
    conn = http.client.HTTPConnection(host, int(port), timeout=5)
    conn.connect()
    return conn


def request(
    conn: http.client.HTTPConnection, method: str, path: str
) -> tuple[int, dict[str, str], bytes]:
    """发一个请求并读回状态码、头、正文。"""
    conn.request(method, path, headers={"Host": "localhost"})
    response = conn.getresponse()
    body = response.read()
    headers = {k.lower(): v for k, v in response.getheaders()}
    return response.status, headers, body


def start_self_instance() -> tuple[Any, Any, Any]:
    """在临时目录里起一个真面板实例，返回 (ctx, http server, cleanup)。

    静态资源从仓库的 `panel/` 拷到 `<dest>/panel/web`，因为面板按
    `$APPDEST/panel/web` 找资产；不拷的话静态检查会因「文件不存在」失败，
    那不是前缀缺陷，是环境没准备好。
    """
    import os
    import shutil
    import tempfile
    import threading

    root = Path(__file__).resolve().parent.parent
    tmp = Path(tempfile.mkdtemp(prefix="gateway-prefix-"))
    data = tmp / "data"
    dest = tmp / "dest"
    (dest / "panel" / "web").mkdir(parents=True, exist_ok=True)
    data.mkdir(parents=True, exist_ok=True)

    for name in ("index.html", "login.html", "first-run.html"):
        src = root / "panel" / name
        if src.is_file():
            shutil.copy2(src, dest / "panel" / "web" / name)
    assets = root / "panel" / "assets"
    if assets.is_dir():
        shutil.copytree(assets, dest / "panel" / "web" / "assets", dirs_exist_ok=True)

    # 挑一个空闲端口（settings.json 不接受 0，且默认 18765 可能被已装实例占着）
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        free_port = probe.getsockname()[1]
    (data / "settings.json").write_text(
        json.dumps({"panel_port": free_port}) + "\n", encoding="utf-8"
    )
    os.environ["NARUTO_DATA_DIR"] = str(data)
    os.environ["NARUTO_APP_DEST"] = str(dest)

    import sys as _sys

    _sys.path.insert(0, str(root / "src"))
    from naruto_fnos.panel import server as panel_server  # noqa: PLC0415

    ctx = panel_server.build_runtime().panel
    httpd = panel_server.build_server(ctx)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    def cleanup() -> None:
        httpd.shutdown()
        httpd.server_close()
        shutil.rmtree(tmp, ignore_errors=True)

    return ctx, httpd, cleanup


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="网关前缀自检（对运行中的面板）")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--socket", help="panel.sock 路径")
    group.add_argument("--tcp", help="host:port")
    group.add_argument(
        "--self-start",
        action="store_true",
        help="自起一个临时面板实例（临时目录 + 库内面板资产），CI 用",
    )
    args = parser.parse_args(argv)

    cleanup = None
    if args.self_start:
        try:
            ctx, httpd, cleanup = start_self_instance()
        except Exception as exc:
            print(f"GATEWAY-PREFIX: SELF-ERROR 起临时实例失败（{type(exc).__name__}: {exc}）")
            return 2
        addr = f"127.0.0.1:{httpd.server_address[1]}"
        connect = lambda: _tcp_conn(addr)  # noqa: E731
        where = f"self-start {addr}"
    else:
        connect = (
            (lambda: _unix_conn(args.socket)) if args.socket else (lambda: _tcp_conn(args.tcp))
        )
        where = args.socket or args.tcp
    print(f"target: {where}")
    print(f"prefix: {PREFIX}（平台短横线形态） dot(必须 404): {DOT_PREFIX}")

    problems: list[str] = []

    # 0) 静态对偶：代码常量必须是平台短横线形态；ui/config 与代码常量一致（点号必红）
    if PREFIX != PLATFORM_HYPHEN_PREFIX:
        problems.append(
            f"gateway.GATEWAY_PREFIX={PREFIX!r} 不是平台短横线形态 {PLATFORM_HYPHEN_PREFIX!r}"
            "（带点前缀会被 trim_http_cgi 跳过不注册，门户 404——0.1.3 事故）"
        )
    try:
        declared = json.loads(UI_CONFIG.read_text(encoding="utf-8"))
        declared_node: dict[str, Any] = next(iter((declared.get(".url") or {}).values()), {})
        declared_prefix = declared_node.get("gatewayPrefix")
        declared_url = declared_node.get("url")
    except (OSError, ValueError) as exc:
        problems.append(f"读不到 {UI_CONFIG}（{type(exc).__name__}: {exc}）")
    else:
        if declared_prefix != PREFIX:
            problems.append(
                f"ui/config gatewayPrefix={declared_prefix!r} 与代码常量 {PREFIX!r} 不一致"
            )
        if declared_url != f"{PREFIX}/":
            problems.append(f"ui/config url={declared_url!r} 应为 {PREFIX}/（带尾斜杠，仿 tgpa）")
        if declared_prefix == DOT_PREFIX:
            problems.append(
                f"ui/config gatewayPrefix 是点号 {DOT_PREFIX!r}（网关不注册，必须改短横线）"
            )

    try:
        probe = connect()
        status, _h, _b = request(probe, "GET", "/api/status")
        probe.close()
    except Exception as exc:  # 连不上就如实报 SELF-ERROR，不冒充通过
        print(f"GATEWAY-PREFIX: SELF-ERROR 连不上面板（{type(exc).__name__}: {exc}）")
        return 2
    if status != 200:
        print(f"GATEWAY-PREFIX: SELF-ERROR /api/status => {status}（面板可能没起来）")
        return 2

    # 1) 根路径与短横线前缀都要 200
    for path in ("/", f"{PREFIX}/"):
        conn = connect()
        code, _h, _b = request(conn, "GET", path)
        conn.close()
        print(f"  GET {path:<32} => {code}")
        if code != 200:
            problems.append(f"{path} => {code}（应为 200；前缀未归一化会导致用户白屏）")

    # 2) /api/config 两条路径都要 200 且 base_path 都是短横线 PREFIX
    for path in ("/api/config", f"{PREFIX}/api/config"):
        conn = connect()
        code, _h, body = request(conn, "GET", path)
        conn.close()
        base_path: Any = None
        if code == 200:
            try:
                base_path = json.loads(body).get("base_path")
            except json.JSONDecodeError:
                base_path = "<非 JSON>"
        print(f"  GET {path:<32} => {code} | base_path={base_path!r}")
        if code != 200:
            problems.append(f"{path} => {code}（应为 200）")
        elif base_path != PREFIX:
            problems.append(f"{path} 的 base_path={base_path!r}（应为 {PREFIX!r}，前端按它拼接口）")

    # 3) 带前缀静态资源
    for path in (f"{PREFIX}/index.html", f"{PREFIX}/assets/app.js"):
        conn = connect()
        code, _h, _b = request(conn, "GET", path)
        conn.close()
        print(f"  GET {path:<32} => {code}")
        if code != 200:
            problems.append(f"{path} => {code}（应为 200；静态资源也必须容忍前缀）")

    # 4) 带前缀的写请求缺 CSRF 头必须 403（不许为了让前缀检查通过而放宽认证）
    conn = connect()
    conn.request(
        "POST",
        f"{PREFIX}/api/auth/mode",
        body=json.dumps({"mode": "always"}),
        headers={"Host": "localhost", "Content-Type": "application/json"},
    )
    response = conn.getresponse()
    payload = response.read()
    conn.close()
    code = response.status
    try:
        err = (json.loads(payload).get("error") or {}).get("code")
    except json.JSONDecodeError:
        err = None
    print(f"  POST {PREFIX}/api/auth/mode （缺 CSRF） => {code} | code={err!r}")
    if code != 403 or err != "missing_request_header":
        problems.append(
            f"带前缀写请求缺 CSRF 头应 403 missing_request_header，实际 {code}/{err!r}"
            "（前缀不能成为放宽认证的通道）"
        )

    # 5) 精确无尾斜杠入口必须 301 补斜杠（相对资源基准；0.1.3 Not Found 的另一半）
    conn = connect()
    code, headers, _b = request(conn, "GET", PREFIX)
    conn.close()
    location = headers.get("location")
    print(f"  GET {PREFIX:<32} => {code} | Location={location!r}")
    if code != 301 or location != PREFIX + "/":
        problems.append(
            f"GET {PREFIX} 应 301 -> {PREFIX}/，实际 {code}/{location!r}"
            "（无尾斜杠时相对资源解析错位，白屏）"
        )

    # 6) 点号前缀必须 404（架构裁定：不留双前缀攻击面）
    for path in (DOT_PREFIX, DOT_PREFIX + "/", DOT_PREFIX + "/api/config"):
        conn = connect()
        code, _h, _b = request(conn, "GET", path)
        conn.close()
        print(f"  GET {path:<32} => {code}")
        if code != 404:
            problems.append(f"{path} => {code}（应为 404；点号前缀不保留兼容）")

    if cleanup is not None:
        cleanup()

    if problems:
        for item in problems:
            print(f"GATEWAY-PREFIX: FINDING {item}")
        print("GATEWAY-PREFIX: FAIL")
        return 1
    print("GATEWAY-PREFIX: PASS（前缀与根路径都可用，base_path 正确，CSRF 未被放宽）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
