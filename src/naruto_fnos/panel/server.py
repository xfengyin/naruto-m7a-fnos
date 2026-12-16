"""面板 HTTP 服务（从 spike 的 panel.py 迁移，按 `docs/api-contract.md` 对齐）。

安全姿势：

- 默认只绑 `127.0.0.1`，不提供改绑 0.0.0.0 的入口；
- 除登录外所有 `/api/*` 未认证一律 401（错误信封 `{"error":{"code","message"}}`）；
- cookie 名 `naruto_session`，HttpOnly + SameSite=Lax，值只存内存；
- 初始密码只在首启页面展示一次，落盘 0600；已存在的 secret 启动时收紧 0600；
- 端口冲突明确报 `port_in_use` 并退出，**不静默换端口**；
- 请求行不进日志（可能带 cookie），日志只写事件与来源 IP。
"""

from __future__ import annotations

import json
import os
import socket
import socketserver
import stat
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlparse

from naruto_fnos import config, gateway
from naruto_fnos.driver.frame import STATUS_CAPTURE_UNUSABLE, FrameStore
from naruto_fnos.panel import admin, auth, guards
from naruto_fnos.panel.qr import (
    STATE_PENDING_SCAN,
    STATE_WAITING_SCAN,
    QrTracker,
    RateLimited,
    ScanPending,
)
from naruto_fnos.session.layers import SessionManager

APPNAME = "com.naruto.fnos"
E_EXECUTOR_UNAVAILABLE = "executor_unavailable"
MAX_BODY_BYTES = 64 * 1024
LOG_TAIL_DEFAULT = 100
LOG_TAIL_MAX = 300

TASK_ORDER = ("mail", "chest", "sign")
TASK_TITLES = {"mail": "邮箱", "chest": "活跃宝箱", "sign": "月签到/一乐拉面"}
TASK_STATES = ("pending", "running", "done", "already_done", "failed", "blocked")
LAYER_STATES = ("ready", "expired", "signed_out", "unknown", "blocked")
RUN_STATES = ("idle", "running", "succeeded", "failed", "blocked")


def now_iso() -> str:
    """带时区的秒级 ISO 时间。"""
    from datetime import datetime

    return datetime.now().astimezone().isoformat(timespec="seconds")


def resolve_data_dir() -> Path:
    """数据目录：优先环境变量，便于测试与 FPK 注入。"""
    return Path(
        os.environ.get("NARUTO_DATA_DIR")
        or os.environ.get("TRIM_PKGVAR")
        or f"/vol1/@appdata/{APPNAME}"
    )


def resolve_app_dest() -> Path:
    """应用安装目录（含 VERSION 与 panel/web 静态资源）。"""
    return Path(
        os.environ.get("NARUTO_APP_DEST")
        or os.environ.get("TRIM_APPDEST")
        or f"/vol1/@appcenter/{APPNAME}"
    )


@dataclass
class PanelContext:
    """处理请求所需的全部状态；测试可直接构造。"""

    data_dir: Path
    app_dest: Path
    version: str = "0.0.0"
    running_port: int | None = None
    sessions: auth.SessionStore = field(default_factory=auth.SessionStore)
    qr: QrTracker = field(default_factory=QrTracker)
    limiter: admin.ConfirmLimiter = field(default_factory=admin.ConfirmLimiter)
    # 由 app.build_app 注入：两层会话、最新帧、驱动状态（可为 None / 空）。
    session: SessionManager | None = None
    frames: FrameStore | None = None
    driver_status: str = "not_started"
    driver_reason: str | None = None
    # 由 app.build_app 注入：驱动、一轮执行器、互斥锁、执行审计日志路径。
    driver: Any = None
    round_executor: Any = None
    run_lock: Any = field(default_factory=threading.Lock)
    run_state: dict[str, Any] = field(default_factory=dict)
    run_state_lock: Any = field(default_factory=threading.Lock)
    session_probe: Any = None
    qr_manager: Any = None
    run_audit_path: Path | None = None
    # 传输层是否是 unix socket（FNOS 应用入口经网关转发时算远端）
    transport_is_unix: bool = False
    web_dir: Path | None = None

    def panel(self) -> config.PanelConfig:
        """当前端口配置（每次请求重新解析，config 回调后无需重启即可显示）。"""
        return config.load_panel_config(self.data_dir, self.running_port)

    def paths(self) -> dict[str, Path]:
        """常用文件路径。"""
        return {
            "network": self.data_dir / "network.json",
            "schedule": self.data_dir / "schedule.json",
            "session_state": self.data_dir / "session_state.json",
            "task_state": self.data_dir / "task_state.json",
            "logs": self.data_dir / "logs",
            "run": self.data_dir / "run",
        }


def ensure_dirs(ctx: PanelContext) -> None:
    """建运行目录并收紧 0700。"""
    for name in ("logs", "run", "backups", "screenshots"):
        path = ctx.data_dir / name
        path.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    try:
        os.chmod(ctx.data_dir, 0o700)
    except OSError:
        pass


def append_event(ctx: PanelContext, message: str) -> None:
    """写运维事件日志（绝不传密钥）。"""
    path = ctx.data_dir / "logs" / "panel-events.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(f"{now_iso()} {message}\n")
    except OSError:
        pass


def read_json_file(path: Path, default: Any) -> Any:
    """读 JSON；缺失或坏掉返回默认值。"""
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def auth_warning(mode: str) -> str | None:
    """免密时必须显式告知用户的风险文案（自检页/README/启动日志同源）。"""
    if mode == config.AUTH_MODE_OFF:
        return "当前免密：任何能打开该入口的人都能操作本应用（含触发任务、改端口、看画面）"
    if mode == config.AUTH_MODE_LOCAL_ONLY:
        return "本机直连免密；经 FNOS 入口（含 FN Connect）访问仍需密码"
    return None


def parse_cookies(header: str) -> dict[str, str]:
    """解析 Cookie 头。"""
    cookies: dict[str, str] = {}
    for part in header.split(";"):
        if "=" in part:
            key, value = part.split("=", 1)
            cookies[key.strip()] = value.strip()
    return cookies


def secret_modes(data_dir: Path) -> list[dict[str, Any]]:
    """自检用：secret 文件权限（不读内容）。"""
    result: list[dict[str, Any]] = []
    for name in (auth.INITIAL_PW_FILENAME, auth.AUTH_FILENAME):
        path = Path(data_dir) / name
        if not path.is_file():
            result.append({"name": name, "exists": False, "mode": None, "ok": True})
            continue
        try:
            mode = path.stat().st_mode & 0o777
        except OSError:
            result.append({"name": name, "exists": True, "mode": None, "ok": False})
            continue
        result.append({"name": name, "exists": True, "mode": f"{mode:03o}", "ok": mode == 0o600})
    return result


def tail_log_lines(ctx: PanelContext, limit: int) -> list[dict[str, str]]:
    """取最近若干条日志（日志本身不写密钥，故无需二次脱敏）。"""
    entries: list[dict[str, str]] = []
    logs_dir = ctx.data_dir / "logs"
    for name in ("scheduler.log", "panel-events.log", "lifecycle.log"):
        path = logs_dir / name
        try:
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                lines = handle.readlines()[-limit:]
        except OSError:
            continue
        for raw in lines:
            text = raw.rstrip("\n")
            if not text:
                continue
            stamp, _, rest = text.partition(" ")
            lowered = text.lower()
            level = "error" if "error" in lowered else "warn" if "block" in lowered else "info"
            entries.append({"time": stamp, "level": level, "source": name, "text": rest or text})
    entries.sort(key=lambda item: item["time"])
    return entries[-limit:]


class PanelServer(ThreadingHTTPServer):
    """带上下文的 HTTP 服务（TCP，仅回环）。"""

    daemon_threads = True
    allow_reuse_address = True
    transport_is_unix = False

    def __init__(self, address: tuple[str, int], ctx: PanelContext) -> None:
        self.ctx = ctx
        super().__init__(address, PanelHandler)


class UnixPanelServer(PanelServer):
    """同一套接口走 unix socket（FNOS 应用入口网关转发）。

    `transport_is_unix = True`：这类请求**一律视为非本机直连**，不享受免密/免确认码。
    """

    address_family = socket.AF_UNIX
    transport_is_unix = True

    def __init__(self, path: str, ctx: PanelContext) -> None:
        self.ctx = ctx
        # unix 地址在运行时就是 str；类型标注按 TCP 的 tuple 写，这里显式 cast。
        address = cast(Any, path)
        ThreadingHTTPServer.__init__(self, address, PanelHandler)

    def server_bind(self) -> None:
        """unix 地址是 str，不能走 HTTPServer 的 host/port 解包。"""
        socketserver.TCPServer.server_bind(self)


class PanelHandler(BaseHTTPRequestHandler):
    """请求处理器。"""

    server_version = "naruto-fnos-panel"
    protocol_version = "HTTP/1.0"

    @property
    def ctx(self) -> PanelContext:
        """上下文挂在 server 上（handler 由 socketserver 实例化，无法传参）。"""
        server = self.server
        if not isinstance(server, PanelServer):
            raise RuntimeError("PanelHandler 必须挂在 PanelServer 上")
        return server.ctx

    def log_message(self, fmt: str, *args: Any) -> None:
        """覆盖默认实现：请求行可能带 cookie，一律不落日志。"""
        return

    def _normalized_path(self) -> str:
        """把请求路径归一化到「面板根」：剥掉网关前缀。

        平台网关**不剥前缀**（实测 ClaudeCode/meowtv 的 socket 只认 `/app/<name>/`），
        所以带前缀与不带前缀两种都要能服务；归一化只在这里做一次，其它路由不要各自判断。

        前缀只有平台注册的短横线形态 `GATEWAY_PREFIX`（`/app/com-naruto-fnos`）；
        0.1.3 及更早的点号前缀不被网关注册、直连层也不保留（架构裁定，不留双前缀攻击面）。
        """
        raw = urlparse(self.path).path
        prefix = gateway.GATEWAY_PREFIX
        if raw == prefix or raw.startswith(prefix + "/"):
            stripped = raw[len(prefix) :]
            return stripped or "/"
        return raw

    def _redirect_entry_without_slash(self) -> bool:
        """入口精确无尾斜杠（GET/HEAD）→ 301 补斜杠，避免相对资源解析错位。

        用户经 FNOS 网关打开入口（不带结尾斜杠）时，页面 200 返回但 `index.html` 的
        相对路径 `assets/app.js` 会被解析到 `/app/assets/…` → 404 白屏。
        这里只对**精确等于** GATEWAY_PREFIX 的 GET/HEAD 发 301 到带斜杠版本（保留 query）；
        带尾斜杠、其它路径、非 GET/HEAD 一律不动，CSRF/认证等安全语义不变。
        """
        parsed = urlparse(self.path)
        if parsed.path != gateway.GATEWAY_PREFIX:
            return False
        target = gateway.GATEWAY_PREFIX + "/"
        if parsed.query:
            target += "?" + parsed.query
        self.send_response(301)
        self.send_header("Location", target)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        return True

    def do_HEAD(self) -> None:
        """HEAD：入口无尾斜杠同样 301；其它路径维持默认 501（行为不变）。"""
        if self._redirect_entry_without_slash():
            return
        self.send_error(501, "HEAD 不支持")

    def _send(
        self,
        status: int,
        body: dict[str, Any] | list[Any] | str | bytes,
        ctype: str = "application/json; charset=utf-8",
        extra: list[tuple[str, str]] | None = None,
    ) -> None:
        if isinstance(body, (dict, list)):
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            raw = body.encode("utf-8")
        else:
            raw = body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for key, value in extra or []:
            self.send_header(key, value)
        self.end_headers()
        if raw:
            self.wfile.write(raw)

    def _error(self, status: int, code: str, message: str = "") -> None:
        self._send(status, {"error": {"code": code, "message": message or code}})

    def _token(self) -> str | None:
        return parse_cookies(self.headers.get("Cookie", "")).get(auth.COOKIE_NAME)

    def _authenticated(self) -> bool:
        return self.ctx.sessions.touch(self._token())

    def _headers_lower(self) -> dict[str, str]:
        """请求头的全小写字典（同一 key 只取第一个值）。"""
        result: dict[str, str] = {}
        for key, value in self.headers.items():
            result.setdefault(key.lower(), value)
        return result

    def _is_local_direct(self) -> bool:
        """是否真的是本机直连（决定能否免确认码）。"""
        panel = self.ctx.panel()
        return guards.is_local_direct(
            client_ip=self._client_ip(),
            headers=self._headers_lower(),
            host_header=self.headers.get("Host"),
            running_port=self.ctx.running_port or panel.port,
            transport_is_unix=bool(getattr(self.server, "transport_is_unix", False)),
        )

    def _authorized(self) -> bool:
        """按 auth.mode 判定；off 全放行，local_only 只放行本机直连。"""
        mode = config.auth_mode(self.ctx.data_dir)
        if mode == config.AUTH_MODE_OFF:
            return True
        if mode == config.AUTH_MODE_LOCAL_ONLY and self._is_local_direct():
            return True
        return self._authenticated()

    def _csrf_blocked(self) -> bool:
        """非 GET/HEAD 的 CSRF 校验；被拒时已发响应，返回 True。"""
        code = guards.csrf_error(
            self.command,
            headers=self._headers_lower(),
            running_port=self.ctx.running_port,
        )
        if code is None:
            return False
        append_event(self.ctx, f"csrf_rejected code={code} ip={self._client_ip()}")
        self._error(403, code, "非只读请求必须带 X-Naruto-Request: 1 且来源必须是本面板")
        return True

    def _require_confirm(self) -> bool:
        """加严类动作的管理确认码校验；本机直连免码。通过返回 True。"""
        if self._is_local_direct():
            return True
        if self.ctx.limiter.locked():
            retry = self.ctx.limiter.retry_after()
            append_event(self.ctx, f"admin_confirm_locked retry_after={retry}")
            self._error(
                429,
                admin.E_CONFIRM_LOCKED,
                f"连续输错确认码，已锁定 {retry} 秒",
            )
            return False
        code = (self.headers.get(guards.CONFIRM_HEADER) or "").strip()
        if not code:
            # 没带码 → 前端据此弹确认框
            self._error(
                403,
                admin.E_CONFIRM_REQUIRED,
                "该操作需要管理确认码（见数据目录 admin_confirm.txt）",
            )
            return False
        if admin.verify_confirm_code(self.ctx.data_dir, code):
            self.ctx.limiter.record_success()
            return True
        self.ctx.limiter.record_failure()
        append_event(self.ctx, f"admin_confirm_rejected ip={self._client_ip()}")
        self._error(403, admin.E_CONFIRM_INVALID, "管理确认码不正确")
        return False

    def _read_json(self) -> tuple[dict[str, Any] | None, int]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None, 400
        if length < 0 or length > MAX_BODY_BYTES:
            return None, 413
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}, 200
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None, 400
        if not isinstance(payload, dict):
            return None, 400
        return payload, 200

    def _client_ip(self) -> str:
        return self.client_address[0] if self.client_address else "unknown"

    def _serve_static(self, name: str) -> bool:
        """从包内静态目录提供文件；不可用返回 False。"""
        web = self.ctx.web_dir
        if web is None:
            return False
        try:
            root = web.resolve()
            target = (web / name).resolve()
            target.relative_to(root)
        except (OSError, ValueError):
            return False
        if not target.is_file():
            return False
        ctype = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
        }.get(target.suffix, "application/octet-stream")
        self._send(200, target.read_bytes(), ctype)
        return True

    def do_GET(self) -> None:
        if self._redirect_entry_without_slash():
            return
        parsed = urlparse(self.path)
        path = self._normalized_path()
        ctx = self.ctx

        if path in ("/", "/index.html"):
            if self._authorized():
                if self._serve_static("index.html"):
                    return
                self._send(200, dashboard_html(), "text/html; charset=utf-8")
                return
            initial = None
            if auth.initial_password_pending(ctx.data_dir):
                initial = auth.consume_initial_password(ctx.data_dir)
                if initial:
                    append_event(ctx, "initial_password_shown_once")
            self._send(401, login_html(initial), "text/html; charset=utf-8")
            return

        if path in ("/login.html", "/first-run.html") or path.startswith("/assets/"):
            if self._serve_static(path.lstrip("/")):
                return
            self._error(404, "not_found", "静态资源不存在")
            return

        if not path.startswith("/api/"):
            self._error(404, "not_found", "接口不存在")
            return
        if path in ("/api/auth/login", "/api/login"):
            self._error(405, "method_not_allowed", "请用 POST 登录")
            return
        if not self._authorized():
            self._error(401, config.E_UNAUTHORIZED, "未认证或会话已失效")
            return

        if path == "/api/status":
            self._send(200, self._status_payload())
            return
        if path in ("/api/config", "/api/settings"):
            self._send(200, self._config_payload())
            return
        if path == "/api/selfcheck":
            self._send(200, self._selfcheck_payload())
            return
        if path == "/api/session":
            self._send(200, self._session_payload())
            return
        if path == "/api/tasks":
            self._send(200, self._tasks_payload())
            return
        if path == "/api/qr":
            self._send(200, self._qr_payload())
            return
        if path == "/api/qr/image":
            self._handle_qr_image()
            return
        if path == "/api/live":
            self._handle_live()
            return
        if path == "/api/screenshot":
            self._error(409, config.E_NOT_READY, "暂无画面")
            return
        if path == "/api/schedule":
            schedule = read_json_file(self.ctx.paths()["schedule"], None)
            if not isinstance(schedule, dict):
                schedule = {"enabled": False, "daily_at": "20:00", "simulate_fail": False}
            self._send(200, schedule)
            return
        if path == "/api/logs":
            query = parse_qs(parsed.query)
            raw_limit = (query.get("limit") or [str(LOG_TAIL_DEFAULT)])[0]
            try:
                limit = max(1, min(LOG_TAIL_MAX, int(raw_limit)))
            except ValueError:
                limit = LOG_TAIL_DEFAULT
            self._send(200, {"entries": tail_log_lines(ctx, limit)})
            return
        self._error(404, "not_found", "接口不存在")

    def do_PUT(self) -> None:
        path = self._normalized_path()
        if path != "/api/config/panel":
            self._error(404, "not_found", "接口不存在")
            return
        if self._csrf_blocked():
            return
        if not self._authorized():
            self._error(401, config.E_UNAUTHORIZED, "未认证或会话已失效")
            return
        # 改端口属于「加严类」：远端必须带管理确认码。
        if not self._require_confirm():
            return
        payload, status = self._read_json()
        if payload is None:
            self._error(status, "bad_request", "请求体不是合法 JSON")
            return
        if "port" not in payload:
            self._error(400, config.E_PORT_INVALID, "缺少 port 字段")
            return
        try:
            config.set_panel_port(self.ctx.data_dir, payload["port"])
        except config.PortError as exc:
            status_code = {
                config.E_PORT_INVALID: 400,
                config.E_PORT_OUT_OF_RANGE: 400,
                config.E_PORT_RESERVED: 400,
                config.E_PORT_READ_ONLY: 403,
                config.E_PORT_IN_USE: 409,
                config.E_PORT_BIND_PERM: 400,
            }.get(exc.code, 400)
            append_event(self.ctx, f"port_change_rejected code={exc.code}")
            self._error(status_code, exc.code, str(exc))
            return
        append_event(self.ctx, "port_changed (needs restart)")
        self._send(
            200,
            {"panel": self.ctx.panel().as_dict(), "needs_restart": True},
        )

    def do_POST(self) -> None:
        path = self._normalized_path()
        if not path.startswith("/api/"):
            self._error(404, "not_found", "接口不存在")
            return
        if self._csrf_blocked():
            return
        if path in ("/api/auth/login", "/api/login"):
            self._handle_login()
            return
        if not self._authorized():
            self._error(401, config.E_UNAUTHORIZED, "未认证或会话已失效")
            return

        if path in ("/api/logout", "/api/auth/logout"):
            self.ctx.sessions.drop(self._token())
            self._send(204, b"", extra=[("Set-Cookie", self._clear_cookie())])
            return
        if path in ("/api/auth/password", "/api/password"):
            self._handle_password()
            return
        if path == "/api/auth/mode":
            self._handle_auth_mode()
            return
        if path == "/api/auth/first-run-ack":
            self._send(200, {"password_changed": auth.password_changed(self.ctx.data_dir)})
            return
        if path in ("/api/config/lan", "/api/network"):
            self._handle_lan()
            return
        if path == "/api/schedule":
            self._handle_schedule()
            return
        if path == "/api/qr/refresh":
            self._handle_qr_refresh()
            return
        if path == "/api/qr/release":
            self.ctx.qr.release()
            self._send(204, b"")
            return
        if path == "/api/run":
            self._handle_run()
            return
        if path == "/api/heartbeat":
            self._handle_heartbeat()
            return
        self._error(404, "not_found", "接口不存在")

    def _cookie(self, token: str) -> str:
        return (
            f"{auth.COOKIE_NAME}={token}; Max-Age={auth.SESSION_IDLE_SECONDS}; "
            "Path=/; HttpOnly; SameSite=Lax"
        )

    def _clear_cookie(self) -> str:
        return f"{auth.COOKIE_NAME}=; Max-Age=0; Path=/; HttpOnly; SameSite=Lax"

    def _status_payload(self) -> dict[str, Any]:
        panel = self.ctx.panel()
        return {
            "app": APPNAME,
            "version": self.ctx.version,
            "bind_host": panel.host,
            "port": panel.port,
            "running_port": panel.running_port,
            "port_source": panel.port_source,
            "cookie_name": auth.COOKIE_NAME,
            "data_dir": str(self.ctx.data_dir),
            "now": now_iso(),
        }

    def _config_payload(self) -> dict[str, Any]:
        panel = self.ctx.panel()
        network = read_json_file(self.ctx.paths()["network"], {})
        if not isinstance(network, dict):
            network = {}
        return {
            "panel": panel.as_dict(),
            "lan": {"enabled": bool(network.get("allow_lan"))},
            "base_path": gateway.GATEWAY_PREFIX,
            "version": self.ctx.version,
        }

    def _selfcheck_payload(self) -> dict[str, Any]:
        panel = self.ctx.panel()
        return {
            "secret_files": secret_modes(self.ctx.data_dir),
            "password_changed": auth.password_changed(self.ctx.data_dir),
            "bind": {
                "host": panel.host,
                "port": panel.port,
                "running_port": panel.running_port,
                "source": panel.port_source,
            },
            "port_error": panel.port_error,
            "auth_mode": panel.auth_mode,
            "auth_warning": auth_warning(panel.auth_mode),
            "admin_confirm": {
                "path": str(admin.confirm_path(self.ctx.data_dir)),
                "available": admin.confirm_path(self.ctx.data_dir).is_file(),
                "locked": self.ctx.limiter.locked(),
            },
            "fnos_entry": {"reachable": None, "note": "阶段 5 实机验收后回填，null 表示未检测"},
            "sessions": self.ctx.sessions.count(),
            "driver": {
                "status": self.ctx.driver_status,
                "reason": self.ctx.driver_reason,
                "has_frame": bool(
                    self.ctx.frames is not None and self.ctx.frames.latest() is not None
                ),
            },
            "version": self.ctx.version,
        }

    def _session_payload(self) -> dict[str, Any]:
        manager = self.ctx.session
        if manager is not None:
            task_state = read_json_file(self.ctx.paths()["task_state"], {})
            run: dict[str, Any] = {}
            if isinstance(task_state, dict):
                run = {
                    "id": task_state.get("date"),
                    "state": str(task_state.get("state", "idle")),
                    "current_task": _current_task(task_state),
                    "started_at": task_state.get("started_at"),
                    "finished_at": task_state.get("finished_at"),
                }
            with self.ctx.run_state_lock:
                live = dict(self.ctx.run_state)
            if live:
                # 运行中的内存状态优先：面板「立即执行」后立刻能看到 running。
                run = {**run, **{k: v for k, v in live.items() if v is not None}}
            schedule = read_json_file(self.ctx.paths()["schedule"], {})
            next_run_at = schedule.get("daily_at") if isinstance(schedule, dict) else None
            payload = manager.as_dict(server_time=now_iso(), next_run_at=next_run_at)
            payload["run"] = {
                "id": run.get("id"),
                "state": run.get("state") if run.get("state") in RUN_STATES else "idle",
                "current_task": run.get("current_task"),
                "started_at": run.get("started_at"),
                "finished_at": run.get("finished_at"),
            }
            return payload
        state = read_json_file(self.ctx.paths()["session_state"], {})
        if not isinstance(state, dict):
            state = {}
        layers: dict[str, Any] = {}
        for key in ("start_layer", "game_layer"):
            raw = state.get(key)
            record = raw if isinstance(raw, dict) else {}
            layer_state = str(record.get("state", "unknown"))
            layers[key] = {
                "state": layer_state if layer_state in LAYER_STATES else "unknown",
                "reason": record.get("reason"),
                "last_ok_at": record.get("last_ok_at"),
                "expires_at": record.get("expires_at"),
            }
        run_raw = state.get("run")
        run = run_raw if isinstance(run_raw, dict) else {}
        run_state = str(run.get("state", "idle"))
        return {
            "server_time": now_iso(),
            "start_layer": layers["start_layer"],
            "game_layer": layers["game_layer"],
            "run": {
                "id": run.get("id"),
                "state": run_state if run_state in RUN_STATES else "idle",
                "current_task": run.get("current_task"),
                "started_at": run.get("started_at"),
                "finished_at": run.get("finished_at"),
            },
            "next_run_at": state.get("next_run_at"),
        }

    def _tasks_payload(self) -> dict[str, Any]:
        task_state = read_json_file(self.ctx.paths()["task_state"], {})
        current: dict[str, Any] = {}
        if isinstance(task_state, dict):
            candidate = task_state.get("tasks")
            if isinstance(candidate, dict):
                current = candidate
        tasks: list[dict[str, Any]] = []
        for task_id in TASK_ORDER:
            raw = current.get(task_id)
            record = raw if isinstance(raw, dict) else {}
            status = str(record.get("status", "pending"))
            tasks.append(
                {
                    "id": task_id,
                    "title": TASK_TITLES[task_id],
                    "status": status if status in TASK_STATES else "pending",
                    "finished_at": record.get("finished_at"),
                    "reason": record.get("reason"),
                }
            )
        return {"order": list(TASK_ORDER), "tasks": tasks}

    def _qr_payload(self) -> dict[str, Any]:
        snapshot = self.ctx.qr.snapshot()
        payload = snapshot.as_dict()
        remaining = snapshot.remaining_seconds
        payload["expires_at"] = None if remaining <= 0 else (self._now_plus(remaining))
        return payload

    def _now_plus(self, seconds: int) -> str:
        from datetime import datetime, timedelta

        return (datetime.now().astimezone() + timedelta(seconds=seconds)).isoformat(
            timespec="seconds"
        )

    def _handle_login(self) -> None:
        payload, status = self._read_json()
        if payload is None:
            self._error(status, "bad_request", "请求体不是合法 JSON")
            return
        password = payload.get("password")
        if not isinstance(password, str) or not auth.verify_password(self.ctx.data_dir, password):
            append_event(self.ctx, f"auth_fail ip={self._client_ip()}")
            self._error(401, "invalid_credentials", "密码错误")
            return
        token = self.ctx.sessions.create()
        append_event(self.ctx, f"auth_ok ip={self._client_ip()}")
        self._send(200, {"ok": True}, extra=[("Set-Cookie", self._cookie(token))])

    def _handle_password(self) -> None:
        payload, status = self._read_json()
        if payload is None:
            self._error(status, "bad_request", "请求体不是合法 JSON")
            return
        old = payload.get("old_password", payload.get("old"))
        new = payload.get("new_password", payload.get("new"))
        if not isinstance(old, str) or not isinstance(new, str):
            self._error(400, "bad_request", "需要 old_password 与 new_password")
            return
        if not auth.verify_password(self.ctx.data_dir, old):
            self._error(401, "invalid_credentials", "当前密码错误")
            return
        if len(new) < 8:
            self._error(400, "password_too_short", "新密码至少 8 位")
            return
        if new == old:
            self._error(400, "password_unchanged", "新密码不能与旧密码相同")
            return
        auth.set_password(self.ctx.data_dir, new)
        self.ctx.sessions.clear()
        append_event(self.ctx, "password_changed")
        self._send(204, b"", extra=[("Set-Cookie", self._clear_cookie())])

    def _handle_lan(self) -> None:
        payload, status = self._read_json()
        if payload is None:
            self._error(status, "bad_request", "请求体不是合法 JSON")
            return
        allow_lan = payload.get("allow_lan", payload.get("enabled"))
        accept_risk = payload.get("accept_risk")
        password = payload.get("password")
        if not isinstance(allow_lan, bool):
            self._error(400, "bad_request", "缺少 enabled")
            return
        if not isinstance(password, str) or not auth.verify_password(self.ctx.data_dir, password):
            self._error(401, "invalid_credentials", "开启局域网需要当前密码")
            return
        if allow_lan and accept_risk is not True:
            self._error(400, "risk_not_accepted", "开启局域网需要显式确认风险")
            return
        if allow_lan:
            if not self._require_confirm():
                return
        elif not self._authenticated():
            self._error(401, config.E_UNAUTHORIZED, "关闭局域网属于降级类动作，需要先登录")
            return
        path = self.ctx.paths()["network"]
        path.parent.mkdir(parents=True, exist_ok=True)
        auth.atomic_write_json(
            path, {"allow_lan": allow_lan, "risk_ack": bool(accept_risk), "updated_at": now_iso()}
        )
        append_event(self.ctx, f"network allow_lan={str(allow_lan).lower()}")
        self._send(200, {"enabled": allow_lan, "restart_required": True})

    def _handle_schedule(self) -> None:
        payload, status = self._read_json()
        if payload is None:
            self._error(status, "bad_request", "请求体不是合法 JSON")
            return
        path = self.ctx.paths()["schedule"]
        current = read_json_file(path, None)
        if not isinstance(current, dict):
            current = {"enabled": False, "daily_at": "20:00", "simulate_fail": False}
        if "enabled" in payload:
            if not isinstance(payload["enabled"], bool):
                self._error(400, "bad_request", "enabled 必须是布尔值")
                return
            current["enabled"] = payload["enabled"]
        if "daily_at" in payload:
            value = payload["daily_at"]
            if not isinstance(value, str) or not _is_hhmm(value):
                self._error(400, "bad_daily_at", "daily_at 必须是 HH:MM")
                return
            current["daily_at"] = value
        if "simulate_fail" in payload:
            if not isinstance(payload["simulate_fail"], bool):
                self._error(400, "bad_request", "simulate_fail 必须是布尔值")
                return
            current["simulate_fail"] = payload["simulate_fail"]
        current["updated_at"] = now_iso()
        auth.atomic_write_json(path, current)
        enabled = str(bool(current.get("enabled"))).lower()
        daily_at = current.get("daily_at")
        simulate_fail = str(bool(current.get("simulate_fail"))).lower()
        append_event(
            self.ctx,
            f"schedule enabled={enabled} daily_at={daily_at} simulate_fail={simulate_fail}",
        )
        self._send(200, current)

    def _handle_heartbeat(self) -> None:
        """cron 心跳：只允许本机直连；只采集一帧，绝不点击。"""
        if not self._is_local_direct():
            self._error(403, "heartbeat_local_only", "心跳只接受本机直连")
            return
        frames = self.ctx.frames
        if frames is None:
            self._send(200, {"driver_status": self.ctx.driver_status, "captured": False})
            return
        captured = False
        try:
            if self.ctx.driver is not None:
                self.ctx.driver.capture()
                captured = True
        except Exception:  # noqa: BLE001 - 心跳失败只回状态，不重试
            captured = False
        status, reason = frames.status()
        layers_summary: dict[str, str] = {}
        probe = self.ctx.session_probe
        if probe is not None and self.ctx.session is not None:
            # 只判态：探测失败由 SessionProbe 落成 blocked(state_ambiguous)，不重试。
            probed = probe.probe()
            self.ctx.session.from_probe(probed)
            layers_summary = {name: layer.state for name, layer in probed.items()}
            # 扫码管理器按 START 层状态维护二维码（只产码/判登录，不代点）。
            manager = self.ctx.qr_manager
            if manager is not None and self.ctx.driver is not None:
                start_state = probed.get("start_layer").state
                try:
                    manager.sync(start_state)
                except Exception:  # noqa: BLE001 - 产码失败只影响码，不影响心跳
                    pass
        self._send(
            200,
            {
                "driver_status": status,
                "driver_reason": reason or self.ctx.driver_reason,
                "captured": captured,
                "layers": layers_summary,
            },
        )

    def _handle_run(self) -> None:
        """执行一轮：单实例互斥（409 busy）+ 审计（谁、何时、结果），如实返回 blocked。"""
        ctx = self.ctx
        executor = ctx.round_executor
        if executor is None:
            # 未装配 ≠ 并发占用：503 明确表达「现在跑不了」，busy 只表示真并发。
            self._append_run_audit("rejected", reason="executor_unavailable", clicks=0)
            self._error(503, E_EXECUTOR_UNAVAILABLE, "任务执行器未就绪，本轮未执行")
            return
        if not ctx.run_lock.acquire(blocking=False):
            self._append_run_audit("busy", reason="already_running", clicks=0)
            self._error(409, config.E_BUSY, "已有一轮在执行，请稍后")
            return
        started_at = now_iso()
        self._set_run_state(state="running", current_task=None, started_at=started_at)
        try:
            frames = ctx.frames
            frame = frames.latest() if frames is not None else None
            if frame is None:
                self._set_run_state(state="blocked", current_task=None, finished_at=now_iso())
                self._append_run_audit("blocked", reason="no_frame", clicks=0)
                self._send(
                    200,
                    {
                        "state": "blocked",
                        "reason": "no_frame",
                        "clicks": 0,
                        "tasks": {},
                        "message": "尚无可用画面，未执行；不会盲点",
                    },
                )
                return
            verdict, result = executor.run(self._today(), content_rect=frame.frame_rect)
            tasks: dict[str, Any] = {}
            state = verdict
            reason: str | None = None
            clicks = 0
            if result is not None:
                tasks = {record.task: record.as_dict() for record in result.tasks}
                state = result.state
                clicks = getattr(executor.flow, "clicks", 0)
                for record in result.tasks:
                    if record.status in ("blocked", "failed") and record.reason:
                        reason = record.reason
                        break
            else:
                reason = "layer_not_ready"
            self._set_run_state(
                state=state,
                current_task=None,
                finished_at=now_iso(),
                reason=reason,
                clicks=clicks,
            )
            self._append_run_audit(state, reason=reason, clicks=clicks)
            self._send(
                200,
                {
                    "state": state,
                    "reason": reason,
                    "clicks": clicks,
                    "tasks": tasks,
                    "message": _run_message(state, reason),
                },
            )
        finally:
            ctx.run_lock.release()

    def _set_run_state(self, **fields: Any) -> None:
        """更新内存里的本轮状态（面板立即能看到 running）。"""
        with self.ctx.run_state_lock:
            self.ctx.run_state.update(fields)

    def _today(self) -> str:
        """本地日期（already_done 只认当天）。"""
        from datetime import datetime

        return datetime.now().astimezone().strftime("%Y-%m-%d")

    def _append_run_audit(self, result: str, *, reason: str | None, clicks: int) -> None:
        """写执行审计（0600，含来源 IP 与免密模式，绝不写账号/画面）。"""
        path = self.ctx.run_audit_path
        if path is None:
            path = self.ctx.data_dir / "run-audit.log"
        payload = {
            "ts": now_iso(),
            "ip": self._client_ip(),
            "auth_mode": config.auth_mode(self.ctx.data_dir),
            "action": "run_round",
            "result": result,
            "reason": reason,
            "clicks": clicks,
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def _handle_live(self) -> None:
        """整帧 PNG + 帧头；无帧时按真实原因返回 not_ready / capture_unusable。"""
        frames = self.ctx.frames
        if frames is None:
            self._error(409, config.E_NOT_READY, f"驱动未启动（{self.ctx.driver_status}）")
            return
        frame = frames.latest()
        if frame is None:
            status, reason = frames.status()
            code = (
                STATUS_CAPTURE_UNUSABLE if status == STATUS_CAPTURE_UNUSABLE else config.E_NOT_READY
            )
            detail = reason or self.ctx.driver_reason or "尚无可用帧"
            self._error(409, code, f"暂无实时画面：{detail}")
            return
        self._send(200, frame.png, "image/png", extra=list(frame.headers().items()))

    def _handle_qr_image(self) -> None:
        """返回会话层注入的真实二维码 PNG（只在内存，不落盘）。"""
        snapshot = self.ctx.qr.snapshot()
        if snapshot.state not in (STATE_PENDING_SCAN, STATE_WAITING_SCAN):
            self._error(409, config.E_QR_CONSUMED, "二维码已失效，请重新获取")
            return
        image = self.ctx.qr.image()
        if not image:
            self._error(409, config.E_NOT_READY, "二维码尚未生成，请稍候")
            return
        self._send(200, image, "image/png")

    def _handle_auth_mode(self) -> None:
        """切换认证模式：提级要确认码，降级要已认证（架构 §8 方向性规则）。"""
        payload, status = self._read_json()
        if payload is None:
            self._error(status, "bad_request", "请求体不是合法 JSON")
            return
        target = payload.get("mode")
        if target not in config.AUTH_MODES:
            self._error(400, config.E_AUTH_MODE_INVALID, "mode 只能是 off/local_only/always")
            return
        if target == config.AUTH_MODE_OFF:
            if not self._authenticated():
                self._error(401, config.E_UNAUTHORIZED, "关闭登录保护需要先登录（降级类动作）")
                return
        else:
            if not self._require_confirm():
                return
        config.set_auth_mode(self.ctx.data_dir, str(target))
        append_event(self.ctx, f"auth_mode set={target}")
        self._send(200, {"mode": target, "port_editable": self.ctx.panel().port_editable})

    def _handle_qr_refresh(self) -> None:
        """换码/取码：有扫码管理器时先按 START 层状态产码（真码经 set_image 注入内存）。

        产码成功（pending_scan 且有图）直接返回；否则走状态机的换码/节流语义。
        """
        manager = self.ctx.qr_manager
        if manager is not None:
            start_state = self._start_state()
            try:
                if manager.sync(start_state):
                    snapshot = self.ctx.qr.snapshot()
                    payload = snapshot.as_dict()
                    payload["expires_at"] = self._now_plus(snapshot.remaining_seconds)
                    self._send(200, payload)
                    return
            except Exception:  # noqa: BLE001 - 产码失败走原状态机语义（409/429）
                pass
        try:
            snapshot = self.ctx.qr.refresh()
        except ScanPending as exc:
            self._error(409, config.E_SCAN_PENDING, str(exc))
            return
        except RateLimited as exc:
            self._error(429, config.E_REFRESH_RATE_LIMITED, str(exc))
            return
        payload = snapshot.as_dict()
        payload["expires_at"] = self._now_plus(snapshot.remaining_seconds)
        self._send(200, payload)

    def _start_state(self) -> str:
        """当前 START 层状态（探测未接线时按 unknown 处理）。"""
        session = self.ctx.session
        if session is not None:
            return str(session.start_layer.state or "unknown")
        return "unknown"


def _run_message(state: str, reason: str | None) -> str:
    """给面板的可读结论（不粉饰 blocked）。"""
    if state == "blocked" and reason and "anchor_unverified" in reason:
        return "锚点尚未在真机验证：本轮未执行任何点击（按设计）"
    if state == "blocked":
        return f"本轮被阻塞：{reason or '需人工处理'}"
    if state == "failed":
        return f"本轮失败：{reason or '见任务详情'}"
    if state == "succeeded":
        return "本轮完成"
    return "本轮已执行"


def _current_task(task_state: dict[str, Any]) -> str | None:
    """从状态文件里找当前进行中的任务 id。"""
    tasks = task_state.get("tasks")
    if not isinstance(tasks, dict):
        return None
    for task_id in TASK_ORDER:
        record = tasks.get(task_id)
        if isinstance(record, dict) and record.get("status") == "running":
            return task_id
    return None


def _is_hhmm(value: str) -> bool:
    """校验 HH:MM（00:00-23:59）。"""
    if len(value) != 5 or value[2] != ":":
        return False
    hours, minutes = value[:2], value[3:]
    return hours.isdigit() and minutes.isdigit() and int(hours) < 24 and int(minutes) < 60


def _escape(text: str) -> str:
    """HTML 转义（初始密码只在这里出现一次）。"""
    return (
        text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    )


def login_html(initial_password: str | None) -> str:
    """兜底登录页（包内没有静态资源时使用）。"""
    banner = ""
    if initial_password:
        banner = (
            '<div class="note"><b>首次启动初始密码（只展示一次）</b><br><code>'
            + _escape(initial_password)
            + "</code><br>请登录后立即修改密码。</div>"
        )
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        "<title>火影日常小助手 登录</title><style>"
        "body{font-family:system-ui,sans-serif;max-width:520px;margin:48px auto;padding:0 16px;color:#222}"
        "input{padding:8px;width:70%}button{padding:8px 16px;margin-left:8px}"
        ".note{background:#fff8e1;border:1px solid #e0b000;padding:12px;border-radius:6px;margin-bottom:16px}"
        ".err{color:#b00020;margin-top:8px}code{font-size:1.1em}</style></head><body>"
        "<h2>火影日常小助手</h2>"
        + banner
        + '<p>请输入面板密码登录。</p><form onsubmit="return login()">'
        '<input id="pw" type="password" autocomplete="current-password" placeholder="面板密码" required>'
        '<button type="submit">登录</button></form><div id="msg" class="err"></div>'
        "<script>async function login(){"
        "const pw=document.getElementById('pw').value;"
        "const r=await fetch('/api/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},"
        "body:JSON.stringify({password:pw})});"
        "if(r.ok){location.reload();}else{document.getElementById('msg').textContent='登录失败';}"
        "return false;}</script></body></html>"
    )


def dashboard_html() -> str:
    """兜底主页面（包内没有静态资源时使用）。"""
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        "<title>火影日常小助手</title></head><body>"
        "<h2>火影日常小助手</h2><p>面板已启动；静态界面资源缺失时显示此页。</p>"
        '<p><button onclick="load()">刷新状态</button> '
        '<button onclick="logout()">退出登录</button></p><pre id="out">读取中…</pre>'
        "<script>async function load(){const r=await fetch('/api/status');"
        "document.getElementById('out').textContent=r.ok?JSON.stringify(await r.json(),null,2):'会话已失效';}"
        "async function logout(){await fetch('/api/auth/logout',{method:'POST'});location.reload();}"
        "load();</script></body></html>"
    )


def build_context(
    data_dir: Path | None = None,
    app_dest: Path | None = None,
    *,
    version: str | None = None,
    web_dir: Path | None = None,
    qr_clock: Callable[[], float] | None = None,
    qr_ttl: int | None = None,
) -> PanelContext:
    """构造上下文：建目录、收紧 secret、生成初始密码。"""
    data = Path(data_dir) if data_dir is not None else resolve_data_dir()
    dest = Path(app_dest) if app_dest is not None else resolve_app_dest()
    if version is None:
        try:
            version = (dest / "VERSION").read_text(encoding="utf-8").strip()
        except OSError:
            version = "0.0.0"
    ctx = PanelContext(data_dir=data, app_dest=dest, version=version or "0.0.0")
    kwargs: dict[str, Any] = {}
    if qr_clock is not None:
        kwargs["clock"] = qr_clock
    if qr_ttl is not None:
        kwargs["ttl_seconds"] = qr_ttl
    ctx.qr = QrTracker(**kwargs)
    ctx.web_dir = web_dir if web_dir is not None else dest / "panel" / "web"
    ensure_dirs(ctx)
    if auth.ensure_auth(data):
        append_event(ctx, "initial_password_generated (value not logged)")
    if admin.ensure_confirm_code(data):
        append_event(ctx, "admin_confirm_generated (value not logged)")
    return ctx


def build_server(
    ctx: PanelContext,
    host: str | None = None,
    port: int | None = None,
) -> PanelServer:
    """按上下文里的端口建服务；端口不可用抛 PortError（不静默换端口）。"""
    panel = ctx.panel()
    bind_host = host or panel.host
    bind_port = panel.port if port is None else port
    try:
        server = PanelServer((bind_host, bind_port), ctx)
    except PermissionError as exc:
        raise config.PortError(
            config.E_PORT_BIND_PERM, f"没有权限绑定 {bind_host}:{bind_port}"
        ) from exc
    except OSError as exc:
        raise config.PortError(
            config.E_PORT_IN_USE, f"端口 {bind_port} 已被占用，请换一个；不会自动改端口"
        ) from exc
    if ctx.running_port is None:
        ctx.running_port = int(server.server_address[1])
    return server


def serve_in_thread(
    ctx: PanelContext, host: str | None = None, port: int | None = None
) -> tuple[PanelServer, threading.Thread]:
    """测试用：后台起服务线程，返回 (server, thread) 以便关闭。"""
    server = build_server(ctx, host=host, port=port)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def build_unix_server(ctx: PanelContext, app_dest: Path | None = None) -> UnixPanelServer:
    """在 `$APPDEST/panel.sock` 上建 unix socket 服务；清陈旧 socket、设 0660。"""
    dest = Path(app_dest) if app_dest is not None else ctx.app_dest
    path = gateway.prepare_socket_path(dest)
    try:
        server = UnixPanelServer(str(path), ctx)
    except OSError as exc:
        raise config.PortError(
            config.E_PORT_BIND_PERM, f"无法创建网关 socket {path}：{exc}"
        ) from exc
    shape = gateway.apply_socket_permissions(path)
    append_event(ctx, f"gateway socket permissions {shape}")
    return server


def serve_unix_in_thread(
    ctx: PanelContext, app_dest: Path | None = None
) -> tuple[UnixPanelServer, threading.Thread]:
    """测试/生产共用：后台起 unix socket 服务。"""
    server = build_unix_server(ctx, app_dest)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def build_runtime() -> Any:
    """生产入口装配：面板 + 会话 + 执行器 + 真实驱动（应用自起 Chromium，0.1.5）。

    `python -m naruto_fnos.panel` 与 `cmd/main` 都走这里，避免「面板起来了但
    /api/run 没有执行器」这类接线断裂。

    0.1.5：驱动不再「留阶段 5」——照参考仓机制由应用自己拉起浏览器（内置/首装
    下载 Chrome for Testing，或 NARUTO_BROWSER 指定），面板接调试端口出画面与二维码；
    浏览器缺失或启动失败只记状态（driver_not_configured/launch_failed），面板照常服务。
    """
    from naruto_fnos import app as app_module
    from naruto_fnos.driver import real as real_driver
    from naruto_fnos.session import real_probe

    data_dir = resolve_data_dir()
    app_dest = resolve_app_dest()
    try:
        return app_module.build_app(
            data_dir,
            app_dest,
            driver_factory=real_driver.real_driver_factory(
                target=app_module.TARGET_START,
                profile_dir=data_dir / "browser" / "profile",
            ),
            target=app_module.TARGET_START,
            probe_factory=real_probe.make_start_probe,
        )
    except Exception as exc:  # noqa: BLE001 - 驱动装配失败不能让面板打不开
        app = app_module.build_app(data_dir, app_dest)
        app.panel.driver_status = "not_ready"
        app.panel.driver_reason = f"driver_not_available: {type(exc).__name__}"
        return app


def main() -> int:
    """面板进程入口：日志必打实际绑定地址、端口来源与配置路径。"""
    ctx = build_runtime().panel
    panel = ctx.panel()
    warning = auth_warning(panel.auth_mode)
    if warning:
        append_event(ctx, f"warn: {warning}")
    append_event(
        ctx,
        f"startup version={ctx.version} auth_mode={panel.auth_mode} "
        f"bind={panel.host} port={panel.port} "
        f"port_source={panel.port_source} entry_mode={panel.entry_mode} "
        f"config={panel.path} cookie={auth.COOKIE_NAME}",
    )
    try:
        server = build_server(ctx)
    except config.PortError as exc:
        append_event(ctx, f"bind_failed code={exc.code} port={panel.port}")
        print(f"{now_iso()} {exc.code} {exc}", flush=True)
        return 1
    print(
        f"{now_iso()} panel listening on {panel.host}:{ctx.running_port} "
        f"version={ctx.version} port_source={panel.port_source}",
        flush=True,
    )
    unix_server: UnixPanelServer | None = None
    unix_path = gateway.socket_path(ctx.app_dest)
    try:
        unix_server, _unix_thread = serve_unix_in_thread(ctx)
        append_event(
            ctx, f"gateway socket listening path={unix_path} mode={oct(gateway.SOCKET_MODE)}"
        )
    except (config.PortError, gateway.GatewayPathError) as exc:
        # 网关 socket 建不起来：面板本身仍要能通过 TCP 使用，日志如实记。
        append_event(ctx, f"warn: gateway socket unavailable: {type(exc).__name__}: {exc}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if unix_server is not None:
            unix_server.server_close()
            try:
                file_mode = unix_path.lstat().st_mode
            except OSError:
                file_mode = 0
            if stat.S_ISSOCK(file_mode):
                try:
                    unix_path.unlink()
                except OSError:
                    pass
    return 0
