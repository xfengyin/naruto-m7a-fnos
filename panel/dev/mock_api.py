#!/usr/bin/env python3
"""面板前端本地联调用的假 API 服务（**不打包进 FPK、不参与 CI 门禁**）。

用途：后端真实面板服务还没接上、或只想复现某个界面状态时，先把前端跑起来。
字段与错误码按 `docs/api-contract.md`（2026-12-16 11:15 定稿）实现。

    python3 panel/dev/mock_api.py --port 18799
    python3 panel/dev/mock_api.py --port 18799 --auth off            # 免密（默认）
    python3 panel/dev/mock_api.py --port 18799 --auth always         # 一律要密码
    python3 panel/dev/mock_api.py --port 18799 --entry-mode port     # 端口只读
    python3 panel/dev/mock_api.py --port 18799 --base-path /app/com.naruto.fnos  # 反代前缀
    python3 panel/dev/mock_api.py --port 18799 --qr-ttl 6            # 短 TTL 便于看换码

联调用特殊值：
- PUT /api/config/panel 传 18766 → 409 port_in_use（验证"被占用"提示）；
- 传保留端口（如 8080）→ 400 port_reserved；
- entry_mode=port → 403 port_read_only。
- POST /api/dev/scan 模拟"已扫码待确认"；POST /api/dev/reset 回到未获取。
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

RESERVED = [22, 80, 443, 3000, 3100, 5000, 5666, 5667, 6099, 8000, 8080, 8088, 8090, 8888, 9000, 9090, 32400]

AUTH_WARNING_OFF = "当前免密：任何能打开该入口的人都能操作本应用（含触发任务、改端口、看画面）"
AUTH_WARNING_LOCAL = "本机直连免密；经 FNOS 入口（含 FN Connect）访问仍需密码"

STATE: dict = {
    "port": 18765,
    "running_port": 18765,
    "recommended": 18765,
    "needs_restart": False,
    "port_error": None,
    "entry_mode": "socket",
    "auth_mode": "off",
    "lan": False,
    "password_changed": False,
    "base_path": "",
    "qr": None,
    "qr_ttl": 118,
    "run": "idle",
    "current_task": None,
    "enforce_auth": False,
    "logged_in": False,
    "require_confirm": False,
    "admin_code": "mock-confirm-code",
    "confirm_fails": 0,
    "locked_until": 0.0,
}

SECRET_FILES = [
    {"name": "initial_password.txt", "exists": True, "mode": "0600", "ok": True},
    {"name": "auth.json", "exists": True, "mode": "0600", "ok": True},
]


def iso(dt: datetime) -> str:
    return dt.astimezone(CST).isoformat(timespec="seconds")


def auth_warning() -> str | None:
    if STATE["auth_mode"] == "off":
        return AUTH_WARNING_OFF
    if STATE["auth_mode"] == "local_only":
        return AUTH_WARNING_LOCAL
    return None


def panel_payload() -> dict:
    editable = STATE["entry_mode"] == "socket"
    return {
        "port": STATE["port"],
        "running_port": STATE["running_port"],
        # ------------------------------------------------------------
        "min_port": 1024,
        "max_port": 65535,
        "reserved_ports": RESERVED,
        "bind_host": "127.0.0.1",
        "needs_restart": STATE["needs_restart"],
        "port_editable": editable,
        "port_source": "panel" if editable else "appcenter",
        "port_error": STATE["port_error"],
        "entry_mode": STATE["entry_mode"],
        "auth_mode": STATE["auth_mode"],
    }


def config_payload() -> dict:
    return {
        "panel": panel_payload(),
        "lan": {"enabled": STATE["lan"]},
        "base_path": STATE["base_path"],
        "version": "0.1.0-mock",
    }


def selfcheck_payload() -> dict:
    return {
        "secret_files": SECRET_FILES,
        "password_changed": STATE["password_changed"],
        "bind": {
            "host": "127.0.0.1",
            "port": STATE["port"],
            "running_port": STATE["running_port"],
            "source": "panel" if STATE["entry_mode"] == "socket" else "appcenter",
        },
        "port_error": STATE["port_error"],
        "auth_mode": STATE["auth_mode"],
        "auth_warning": auth_warning(),
        "fnos_entry": {"reachable": None, "note": "阶段 5 实机验收后回填，null 表示未检测"},
        "sessions": 1 if STATE["auth_mode"] != "off" else 0,
        "version": "0.1.0-mock",
    }


def qr_payload() -> dict:
    qr = STATE["qr"]
    if qr is None:
        return {"layer": "start", "state": "invalidated", "expires_at": None,
                "ttl_seconds": STATE["qr_ttl"], "refresh_count": 0, "decode_ok": False}
    expires = qr["issued_at"] + timedelta(seconds=qr["ttl"])
    now = datetime.now(CST)
    if qr["state"] == "waiting_scan":
        state = "waiting_scan"
    elif qr["state"] == "consumed":
        state = "consumed"
    elif now >= expires:
        state = "expired"
    else:
        state = "pending_scan"
    return {
        "layer": "start",
        "state": state,
        "expires_at": iso(expires),
        "ttl_seconds": qr["ttl"],
        "refresh_count": qr["refresh_count"],
        "decode_ok": qr["state"] != "invalidated",
    }


def new_qr(refresh_count: int) -> None:
    STATE["qr"] = {
        "issued_at": datetime.now(CST),
        "ttl": STATE["qr_ttl"],
        "refresh_count": refresh_count,
        "state": "pending_scan",
    }


def session_payload() -> dict:
    now = datetime.now(CST)
    start_state = "ready" if STATE["run"] != "idle" else "expired"
    return {
        "server_time": iso(now),
        "start_layer": {
            "state": start_state,
            "reason": None,
            "last_ok_at": iso(now - timedelta(hours=3)),
            "expires_at": None if start_state == "expired" else iso(now + timedelta(hours=2)),
        },
        "game_layer": {
            "state": "ready" if STATE["run"] == "running" else "signed_out",
            "reason": None,
            "last_ok_at": iso(now - timedelta(minutes=20)),
            "expires_at": None,
        },
        "run": {
            "id": None if STATE["run"] == "idle" else "mock-run-1",
            "state": STATE["run"],
            "current_task": STATE["current_task"],
            "started_at": None if STATE["run"] == "idle" else iso(now - timedelta(minutes=1)),
            "finished_at": None,
        },
        "next_run_at": iso((now + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)),
    }


def tasks_payload() -> dict:
    now = datetime.now(CST)
    finished = STATE["run"] in ("succeeded", "failed")
    return {
        "order": ["mail", "chest", "sign"],
        "tasks": [
            {
                "id": "mail",
                "title": "邮箱",
                "status": "done" if finished else "pending",
                "finished_at": iso(now - timedelta(minutes=4)) if finished else None,
                "reason": None,
            },
            {
                "id": "chest",
                "title": "活跃宝箱",
                "status": "done" if finished else "pending",
                "finished_at": iso(now - timedelta(minutes=3)) if finished else None,
                "reason": None,
            },
            {
                "id": "sign",
                "title": "月签到/一乐拉面",
                "status": "already_done" if finished else "pending",
                "finished_at": None,
                "reason": "两项均已是终态" if finished else None,
            },
        ],
    }


def logs_payload() -> dict:
    now = datetime.now(CST)
    entries = [
        {"time": iso(now - timedelta(minutes=6)), "level": "info", "source": "scheduler.log",
         "text": "round_start auth_mode=" + STATE["auth_mode"]},
        {"time": iso(now - timedelta(minutes=5)), "level": "info", "source": "scheduler.log",
         "text": "task mail done"},
        {"time": iso(now - timedelta(minutes=3)), "level": "warn", "source": "panel-events.log",
         "text": "auth_mode_changed mode=" + STATE["auth_mode"]},
    ]
    return {"entries": entries}


PUBLIC_PATHS = {"/api/auth/login", "/api/auth/first-run-ack"}


def csrf_ok(handler) -> bool:
    """契约：非 GET 必须带 X-Naruto-Request: 1。"""
    return handler.headers.get("X-Naruto-Request") == "1"


CONFIRM_REQUIRED_PATHS = {"/api/config/panel", "/api/config/lan", "/api/auth/mode"}


def check_confirm(body: dict, path: str, method: str) -> tuple[bool, dict | None]:
    """加严类动作需要一次性管理确认码；降级类（关 LAN、回 off）不需要。

    返回 (放行?, 错误响应)。
    """
    if not STATE["require_confirm"]:
        return True, None
    import time as _time

    if _time.time() < STATE["locked_until"]:
        return False, {"code": "confirm_code_locked", "message": "确认码错误次数过多，已锁定 60 秒"}

    if path == "/api/config/lan" and not body.get("enabled"):
        return True, None  # 关闭 LAN 是降级：只要已认证
    if path == "/api/auth/mode":
        order = {"off": 0, "local_only": 1, "always": 2}
        target = body.get("mode")
        current = STATE["auth_mode"]
        if order.get(target, 0) <= order.get(current, 0):
            return True, None  # 降级：只要已认证
    code = str(body.get("confirm_code") or "")
    if code and code == STATE["admin_code"]:
        STATE["confirm_fails"] = 0
        return True, None
    if code:
        STATE["confirm_fails"] += 1
        if STATE["confirm_fails"] >= 5:
            STATE["locked_until"] = _time.time() + 60
            return False, {"code": "confirm_code_locked", "message": "确认码错误次数过多，已锁定 60 秒"}
        return False, {"code": "confirm_code_invalid", "message": "确认码不正确"}
    return False, {"code": "admin_confirm_required", "message": "该操作需要一次性管理确认码"}


def needs_auth(path: str) -> bool:
    """只有 /api/* 受保护；静态页与登录页必须能打开，否则用户没法登录。"""
    if not path.startswith("/api/"):
        return False
    if not STATE["enforce_auth"] or STATE["auth_mode"] == "off":
        return False
    if path in PUBLIC_PATHS:
        return False
    return not STATE["logged_in"]


class Handler(BaseHTTPRequestHandler):
    server_version = "PanelMock/0.2"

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

    def _error(self, status: int, code: str, message: str) -> None:
        self._json(status, {"error": {"code": code, "message": message}})

    def _static(self, path: str) -> None:
        rel = path.lstrip("/") or "index.html"
        target = (PANEL_DIR / rel).resolve()
        if not str(target).startswith(str(PANEL_DIR)) or not target.is_file():
            self._error(404, "not_found", "文件不存在")
            return
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        # ------------------------------------------------------------
            ctype += "; charset=utf-8"
        self._send(200, target.read_bytes(), ctype)

    def _path(self) -> str:
        path = urlsplit(self.path).path
        base = STATE["base_path"].rstrip("/")
        if base and path.startswith(base):
            path = path[len(base):] or "/"
        elif base and path != "/":
            self._error(404, "bad_prefix", "请带上反代前缀访问")
            raise LookupError
        return path

    # ---------- 路由 ----------
    def do_GET(self):  # noqa: N802
        try:
            path = self._path()
        except LookupError:
            return
        if needs_auth(path):
            return self._error(401, "unauthorized", "未认证或会话已失效")
        if path == "/api/config":
            return self._json(200, config_payload())
        if path == "/api/selfcheck":
            return self._json(200, selfcheck_payload())
        if path == "/api/session":
            return self._json(200, session_payload())
        if path == "/api/tasks":
            return self._json(200, tasks_payload())
        if path == "/api/qr":
            return self._json(200, qr_payload())
        if path == "/api/qr/image":
            q = qr_payload()
            if q["state"] in ("pending_scan", "waiting_scan"):
                px = base64.b64decode(
                    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
                )
                return self._send(200, px, "image/png")
            if q["state"] == "invalidated":
                return self._error(409, "not_ready", "二维码未就绪，等待换码")
            return self._error(409, "qr_consumed", "二维码已失效，请重新获取")
        if path == "/api/live":
            if STATE["run"] == "running":
                return self._error(409, "no_frame", "已进入游戏，正在取首帧")
            return self._error(409, "not_ready", "游戏层未就绪，暂无实时画面")
        if path == "/api/logs":
            return self._json(200, logs_payload())
        if path == "/first-run.html":
            html = (PANEL_DIR / "first-run.html").read_text(encoding="utf-8")
            return self._send(
                200,
                html.replace("__INITIAL_PASSWORD__", "mock-init-pw-9f2a7c").encode(),
                "text/html; charset=utf-8",
            )
        return self._static(path)

    def do_POST(self):  # noqa: N802
        try:
            path = self._path()
        except LookupError:
            return
        if not csrf_ok(self):
            return self._error(403, "missing_request_header", "缺少 X-Naruto-Request 头")
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            body = {}

        if path == "/api/auth/login":
            if body.get("password") == "mock-init-pw-9f2a7c":
                STATE["logged_in"] = True
                return self._json(200, {"ok": True})
            return self._error(401, "invalid_credentials", "密码错误")
        if path == "/api/auth/first-run-ack":
            return self._json(200, {"ok": True})
        if path == "/api/auth/logout":
            STATE["logged_in"] = False
            return self._json(204, {})
        if path == "/api/auth/password":
            old = body.get("old_password") or body.get("old")
            new = body.get("new_password") or body.get("new") or ""
            if old != "mock-init-pw-9f2a7c":
                return self._error(401, "invalid_credentials", "当前密码错误")
            if len(new) < 8:
                return self._error(400, "password_too_short", "新密码至少 8 位")
            STATE["password_changed"] = True
            return self._json(200, {"ok": True})
        if path == "/api/run":
            STATE["run"] = "running"
            STATE["current_task"] = "mail"
            return self._json(202, {"ok": True, "run_id": "mock-" + secrets.token_hex(4)})
        if path == "/api/qr/refresh":
            qr = STATE["qr"]
            if qr is not None and qr["state"] == "waiting_scan":
                return self._error(409, "scan_pending", "二维码已被扫描，正在等待确认；此时换码会作废本次登录")
            count = (qr["refresh_count"] + 1) if qr else 0
            new_qr(count)
            return self._json(200, qr_payload())
        if path == "/api/qr/release":
            if STATE["qr"] is not None:
                STATE["qr"]["state"] = "invalidated"
            return self._json(204, {})
        if needs_auth(path):
            return self._error(401, "unauthorized", "未认证或会话已失效")
        if path in ("/api/auth/mode", "/api/config/auth"):
            mode = body.get("mode")
            if mode not in ("off", "local_only", "always"):
                return self._error(400, "bad_request", "auth.mode 只能是 off / local_only / always")
            ok, err = check_confirm(body, "/api/auth/mode", "POST")
            if not ok and err:
                return self._error(403, err["code"], err["message"])
            STATE["auth_mode"] = mode
            return self._json(200, {"panel": panel_payload()})
        if path == "/api/config/lan":
            ok, err = check_confirm(body, "/api/config/lan", "POST")
            if not ok and err:
                return self._error(403, err["code"], err["message"])
            STATE["lan"] = bool(body.get("enabled"))
            return self._json(200, {"ok": True})
        if path == "/api/dev/scan":  # 仅联调：模拟"手机已扫码、待确认"
            if STATE["qr"] is None:
                return self._error(409, "no_qr", "还没有二维码")
            STATE["qr"]["state"] = "waiting_scan"
            return self._json(200, qr_payload())
        if path == "/api/dev/reset":  # 仅联调：回到干净状态
            STATE["qr"] = None
            STATE["run"] = "idle"
            STATE["current_task"] = None
            STATE["logged_in"] = False
            return self._json(200, {"ok": True})
        return self._error(404, "not_found", "接口不存在")

    def do_PUT(self):  # noqa: N802
        try:
            path = self._path()
        except LookupError:
            return
        if not csrf_ok(self):
            return self._error(403, "missing_request_header", "缺少 X-Naruto-Request 头")
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            body = {}

        if path == "/api/config/panel":
            if STATE["entry_mode"] != "socket":
                return self._error(403, "port_read_only", "当前入口模式下端口只读，请在应用中心配置")
            raw_port = body.get("port")
            # ------------------------------------------------------------
                return self._error(400, "port_invalid", "端口必须是整数")
            if not 1024 <= raw_port <= 65535:
                return self._error(400, "port_out_of_range", "端口必须在 1024-65535 之间")
            if raw_port in RESERVED:
                return self._error(400, "port_reserved", f"端口 {raw_port} 是常见软件端口，请换一个")
            if raw_port == 18766:  # 故意模拟"被别的服务占用"
                return self._error(409, "port_in_use", f"端口 {raw_port} 被占用；不会自动换端口")
            ok, err = check_confirm(body, "/api/config/panel", "PUT")
            if not ok and err:
                return self._error(403, err["code"], err["message"])
            STATE["port"] = raw_port
            STATE["needs_restart"] = True
            return self._json(200, {"panel": panel_payload(), "needs_restart": True})
        return self._error(404, "not_found", "接口不存在")

    def log_message(self, fmt, *args):  # noqa: A003 - 联调服务不记录访问日志
        return


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=18799)
    ap.add_argument("--qr-ttl", type=int, default=118, help="二维码有效秒数（联调可调短）")
    ap.add_argument("--auth", default="off", choices=["off", "local_only", "always"])
    ap.add_argument("--entry-mode", default="socket", choices=["socket", "port"])
    ap.add_argument("--base-path", default="", help="模拟反代前缀，例如 /app/com.naruto.fnos")
    ap.add_argument("--port-error", default="", help="模拟上次端口设置失败的错误码")
    ap.add_argument("--enforce-auth", action="store_true", help="按 auth.mode 真的返回 401（验证登录页跳转）")
    ap.add_argument(
        "--require-confirm",
        action="store_true",
        help="加严类动作必须带确认码（模拟远端访问；确认码 mock-confirm-code）",
    )
    args = ap.parse_args()

    STATE["qr_ttl"] = args.qr_ttl
    STATE["auth_mode"] = args.auth
    STATE["entry_mode"] = args.entry_mode
    STATE["base_path"] = args.base_path.rstrip("/")
    STATE["port_error"] = args.port_error or None
    STATE["enforce_auth"] = args.enforce_auth
    STATE["require_confirm"] = args.require_confirm

    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    root = STATE["base_path"] + "/" if STATE["base_path"] else "/"
    print(f"mock panel: http://{args.host}:{args.port}{root}  (Ctrl+C 结束)")
    print(f"  auth={args.auth} entry_mode={args.entry_mode} base_path={STATE['base_path'] or '-'}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
