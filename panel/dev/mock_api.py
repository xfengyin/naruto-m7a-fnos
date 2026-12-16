#!/usr/bin/env python3
"""面板前端本地联调用的假 API 服务（**不打包进 FPK，不参与 CI 门禁**）。

用途：在后端真实 panel 服务还没接上时，先让前端页面能跑起来自查布局、状态机
和接口约定；也方便测试同学在改动 UI 前复现问题。

    python3 panel/dev/mock_api.py --port 18799
    # 浏览器打开 http://127.0.0.1:18799/

约定与真实服务一致（见 panel/assets/api.js 顶部注释）：
- PUT /api/config/panel 传 18766 时模拟「端口被占用」409，用于验证错误提示；
  传黑名单端口（如 8080）时模拟 400 port_reserved。
- GET  /api/live 在没有游戏画面时返回 409 not_ready。
- GET  /api/qr 的状态按时钟自动推进：qr_ready -> expired，用于验证换码倒计时。
"""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import secrets
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

PANEL_DIR = Path(__file__).resolve().parent.parent
CST = timezone(timedelta(hours=8))

RESERVED = [80, 443, 3000, 3100, 3306, 5432, 5666, 6379, 8000, 8080, 8081, 8088, 8090, 8123,
            8443, 8888, 9000, 9090, 9443, 32417, 32400]

STATE = {
    "port": 18765,
    "recommended": 18765,
    "needs_restart": False,
    "lan": False,
    "password_changed": False,
    "qr": None,          # {"issued_at": datetime, "ttl": 118, "refresh_count": int, "scanned": bool}
    "run": "idle",
    "qr_ttl": 118,
}

SECRET_FILES = [
    {"name": "initial_password.txt", "mode": "0600", "ok": True},
    {"name": "auth.json", "mode": "0600", "ok": True},
]


def iso(dt: datetime) -> str:
    return dt.astimezone(CST).isoformat(timespec="seconds")


def qr_state(now: datetime) -> dict:
    qr = STATE["qr"]
    if qr is None:
        return {"state": "none", "layer": "start", "decode_ok": False}
    expires = qr["issued_at"] + timedelta(seconds=qr["ttl"])
    if qr["scanned"]:
        state = "waiting_scan"
    elif now >= expires:
        state = "expired"
    else:
        state = "qr_ready"
    return {
        "state": state,
        "layer": "start",
        "expires_at": iso(expires),
        "ttl_seconds": qr["ttl"],
        "refresh_count": qr["refresh_count"],
        "decode_ok": True,
    }


def session_payload(now: datetime) -> dict:
    q = qr_state(now)
    if STATE["password_changed"] is False and q["state"] in ("qr_ready", "waiting_scan"):
        start = {"state": q["state"], "expires_at": q.get("expires_at")}
    else:
        start = {
            "state": "need_login",
            "expires_at": None,
        }
    game = {"state": "not_entered", "since": None}
    return {
        "start_layer": start,
        "game_layer": game,
        "run": {
            "state": STATE["run"],
            "started_at": None if STATE["run"] == "idle" else iso(now),
        },
        "next_run_at": iso((now + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)),
    }


def tasks_payload() -> dict:
    return {
        "order": ["mail", "chest", "sign_ramen"],
        "tasks": [
            {"key": "mail", "state": "done", "done_at": iso(datetime.now(CST) - timedelta(minutes=4))},
            {"key": "chest", "state": "done", "done_at": iso(datetime.now(CST) - timedelta(minutes=3))},
            {"key": "sign_ramen", "state": "already_done", "note": "两项均已是终态"},
        ],
    }


def config_payload() -> dict:
    return {
        "panel": {
            "port": STATE["port"],
            "recommended_port": STATE["recommended"],
            "min_port": 1024,
            "max_port": 65535,
            "reserved_ports": RESERVED,
            "needs_restart": STATE["needs_restart"],
            "bind_host": "127.0.0.1",
            "fnos_entry_note": "经 FNOS 应用中心入口访问（含 FN Connect）",
        },
        "lan": {"enabled": STATE["lan"]},
        "version": "0.1.0-mock",
        "data_dir": "/vol1/@appdata/com.naruto.fnos",
    }


def selfcheck_payload() -> dict:
    return {
        "secret_files": SECRET_FILES,
        "password_changed": STATE["password_changed"],
        "bind": {"host": "127.0.0.1", "port": STATE["port"]},
        "fnos_entry": {"reachable": None, "note": "mock：未检测"},
        "version": "0.1.0-mock",
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "PanelMock/0.1"

    # ---------- 输出 ----------
    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload: dict) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _static(self, path: str) -> None:
        rel = path.lstrip("/") or "index.html"
        target = (PANEL_DIR / rel).resolve()
        if not str(target).startswith(str(PANEL_DIR)) or not target.is_file():
            self._json(404, {"message": "not found"})
            return
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self._send(200, target.read_bytes(), ctype)

    # ---------- 路由 ----------
    def do_GET(self):  # noqa: N802
        path = urlsplit(self.path).path
        now = datetime.now(CST)
        if path == "/api/session":
            return self._json(200, session_payload(now))
        if path == "/api/tasks":
            return self._json(200, tasks_payload())
        if path == "/api/config":
            return self._json(200, config_payload())
        if path == "/api/selfcheck":
            return self._json(200, selfcheck_payload())
        if path == "/api/qr":
            return self._json(200, qr_state(now))
        if path == "/api/qr/image":
            # 1x1 白点占位，真实服务返回内存里的二维码 PNG
            px = base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
            )
            return self._send(200, px, "image/png")
        if path == "/api/live":
            return self._json(409, {"code": "not_ready", "message": "尚未进入游戏"})
        if path == "/api/logs":
            items = [
                {"ts": iso(now - timedelta(minutes=6)), "level": "info", "msg": "scheduler: 计划触发一轮"},
                {"ts": iso(now - timedelta(minutes=5)), "level": "info", "msg": "task mail: done"},
                {"ts": iso(now - timedelta(minutes=4)), "level": "info", "msg": "task chest: done"},
                {"ts": iso(now - timedelta(minutes=3)), "level": "warn", "msg": "task sign_ramen: already_done"},
                {"ts": iso(now - timedelta(minutes=2)), "level": "info", "msg": "round finished in 214s"},
            ]
            return self._json(200, {"items": items})
        if path in ("/first-run.html",):
            html = (PANEL_DIR / "first-run.html").read_text(encoding="utf-8")
            return self._send(200, html.replace("__INITIAL_PASSWORD_PLACEHOLDER__", "mock-init-pw-9f2a7c").encode(),
                              "text/html; charset=utf-8")
        return self._static(path)

    def do_POST(self):  # noqa: N802
        path = urlsplit(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            body = {}

        if path == "/api/auth/login":
            if body.get("password") == "mock-init-pw-9f2a7c":
                return self._json(200, {"ok": True})
            return self._json(401, {"code": "bad_password", "message": "密码不正确"})
        if path == "/api/auth/first-run-ack":
            return self._json(200, {"ok": True})
        if path == "/api/auth/logout":
            return self._json(200, {"ok": True})
        if path == "/api/auth/password":
            old = body.get("old")
            new = body.get("new") or ""
            if old != "mock-init-pw-9f2a7c":
                return self._json(400, {"code": "bad_password", "message": "当前密码不正确"})
            if len(new) < 12:
                return self._json(400, {"code": "password_too_short", "message": "新密码至少 12 位"})
            STATE["password_changed"] = True
            return self._json(200, {"ok": True})
        if path == "/api/run":
            STATE["run"] = "running"
            return self._json(202, {"ok": True, "run_id": "mock-" + secrets.token_hex(4)})
        if path == "/api/qr/refresh":
            qr = STATE["qr"]
            if qr is not None and qr.get("scanned"):
                # 已扫描待确认：换码会把用户这次登录作废，必须拒绝
                return self._json(409, {"code": "scan_pending",
                                        "message": "已扫描待确认，不能换码"})
            STATE["qr"] = {
                "issued_at": datetime.now(CST),
                "ttl": STATE["qr_ttl"],
                "refresh_count": (qr["refresh_count"] + 1) if qr else 0,
                "scanned": False,
            }
            return self._json(200, qr_state(datetime.now(CST)))
        if path == "/api/dev/reset":  # 仅联调：重置到"未获取二维码"的干净状态
            STATE["qr"] = None
            STATE["run"] = "idle"
            return self._json(200, {"ok": True})
        if path == "/api/dev/scan":  # 仅联调：模拟"手机已扫码、待确认"
            if STATE["qr"] is not None:
                STATE["qr"]["scanned"] = True
                return self._json(200, qr_state(datetime.now(CST)))
            return self._json(409, {"code": "no_qr", "message": "还没有二维码"})
        if path == "/api/qr/release":
            STATE["qr"] = None
            return self._json(200, {"ok": True})
        if path == "/api/config/lan":
            STATE["lan"] = bool(body.get("enabled"))
            return self._json(200, {"ok": True})
        return self._json(404, {"message": "not found"})

    def do_PUT(self):  # noqa: N802
        path = urlsplit(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            body = {}

        if path == "/api/config/panel":
            raw_port = body.get("port")
            if not isinstance(raw_port, int) or not 1024 <= raw_port <= 65535:
                return self._json(400, {"code": "port_out_of_range", "message": "端口必须在 1024-65535 之间"})
            if raw_port in RESERVED:
                return self._json(400, {"code": "port_reserved", "message": f"端口 {raw_port} 是常见软件端口，请换一个"})
            if raw_port == 18766:  # 故意模拟"被别的服务占用"
                return self._json(409, {"code": "port_in_use", "port": raw_port, "message": f"端口 {raw_port} 被占用"})
            STATE["port"] = raw_port
            STATE["needs_restart"] = True
            return self._json(200, {"ok": True, "port": raw_port, "needs_restart": True})
        return self._json(404, {"message": "not found"})

    def log_message(self, fmt, *args):  # noqa: A003 - 联调服务不记录访问日志
        return


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=18799)
    ap.add_argument("--qr-ttl", type=int, default=118, help="二维码有效秒数（联调可调短）")
    args = ap.parse_args()
    STATE["qr_ttl"] = args.qr_ttl
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"mock panel: http://{args.host}:{args.port}/  (Ctrl+C 结束)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
