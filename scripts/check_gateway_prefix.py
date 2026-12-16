#!/usr/bin/env python3
"""网关前缀自检：应用必须自己服务 `/app/<appname>` 路径（平台网关**不剥前缀**）。

2026-12-16 实测背景（用已装应用直连 socket 判定平台约定）：
  ClaudeCode  / => 404、/app/ClaudeCode/ => 200
  meowtv      / => 404、/app/meowtv/ => 200
  fnmedia-ext / => 301、/app/fnmedia-ext/ => 200
⇒ 网关把 `/app/<name>` 原样透传，应用自己不处理前缀就会 404/白屏。
我们 0.1.2 正是这样（`/app/com.naruto.fnos/` => 404），用户点入口必然打不开。

本脚本对**运行中的面板**（unix socket 优先）做对偶检查：
  1. `/` 与 `/app/<appname>/` 都必须 200（前缀被归一化）；
  2. 两条路径的 `/api/config` 都必须 200，且 `base_path` 都是 `/app/<appname>`；
  3. 带前缀的静态资源（index.html / assets/app.js）必须 200；
  4. 带前缀的写请求**缺 CSRF 头**必须 403 `missing_request_header`
     —— 防止「顺手放宽认证」来让前缀检查通过。

用法：
    python3 scripts/check_gateway_prefix.py --socket /path/to/panel.sock
    python3 scripts/check_gateway_prefix.py --tcp 127.0.0.1:18765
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

APPNAME = "com.naruto.fnos"
PREFIX = f"/app/{APPNAME}"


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
    print(f"prefix: {PREFIX}")

    problems: list[str] = []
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

    # 1) 根路径与前缀路径都要 200
    for path in ("/", f"{PREFIX}/"):
        conn = connect()
        code, _h, _b = request(conn, "GET", path)
        conn.close()
        print(f"  GET {path:<32} => {code}")
        if code != 200:
            problems.append(f"{path} => {code}（应为 200；前缀未归一化会导致用户白屏）")

    # 2) /api/config 两条路径都要 200 且 base_path 正确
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
