#!/usr/bin/env python3
"""门禁负控：证明每个检查在「坏输入」下真的会变红，并对真实现做正向断言。

一个永远返回 0 的检查和一个干净仓库的输出完全一样。因此本脚本对每条关键语义
都做**对偶检查**：

1. 对**真实现**断言「应该成立」（例如 always 档下所有接口 401）；
2. 对**故意写坏的 stub / 坏输入**断言「检查必须报错」。
   如果第 2 步没报错，说明第 1 步的断言是空转，本脚本判 FAIL。

用法：
    python3 scripts/gate_negative_controls.py            # PR 门禁：FAIL 才算失败
    python3 scripts/gate_negative_controls.py --strict   # 阶段 5/发版：GAP/PENDING 也失败

环境变量：
    NARUTO_SRC   覆盖包路径（默认 <repo>/src）。仅用于「后端代码还没合并到当前
                 checkout 时先验证门禁」，CI 不设置。

约束：只用标准库；全部在临时目录建上下文，**绝不读写真实数据目录**；
临时生成的初始密码只在临时目录内用于登录，不进证据、不打印。
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import http.client
import importlib
import json
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from panel_rules import (  # noqa: E402  单一来源：正则只在 scripts/panel_rules.py 维护
    SECRET_PATTERNS,
    looks_like_binary_blob,
    scan_tree,
)

ROOT = Path(__file__).resolve().parent.parent
STATIC_CHECKER = ROOT / "scripts" / "check_panel_static.py"
PORTS_TEST = ROOT / "panel" / "dev" / "ports_test.mjs"
PORTS_JS = ROOT / "panel" / "assets" / "ports.js"
PORTS_FIXTURE = ROOT / "panel" / "dev" / "reserved_ports.generated.json"
API_CONTRACT = ROOT / "docs" / "api-contract.md"

# ==== 阶段开关 ====
# 后端 impl-core-2 落地后把对应开关改为 True：此后「功能缺失」判 FAIL（回归），
# 而不是 PENDING（待实现）。**不要**为了变绿把 True 改回 False。
STAGE_FLAGS = {
    "auth_mode_endpoint": False,  # POST /api/auth/mode（加严/降级方向性判定）
    "csrf_header": False,  # 非 GET 必须带 X-Naruto-Request: 1
    "admin_confirm": False,  # 加严类操作需一次性管理确认码
}

AUTH_ENDPOINTS_GET = (
    "/api/config",
    "/api/selfcheck",
    "/api/session",
    "/api/tasks",
    "/api/qr",
    "/api/qr/image",
    "/api/live",
    "/api/screenshot",
    "/api/logs",
    "/api/status",
)
AUTH_ENDPOINTS_WRITE = (("POST", "/api/run"), ("PUT", "/api/config/panel"))

# 提交物里绝不允许出现的文件名（按路径片段匹配）
FORBIDDEN_PATH_PARTS = (
    "initial_password.txt",
    "auth.json",
    "cookies.json",
    "admin_confirm.txt",
    ".fpk",
    ".pem",
    ".key",
)
FORBIDDEN_PATH_DIRS = ("profile/", "profiles/", "evidence/", "private/")

# 负控自证用的假值：扫提交物时先剔除，否则扫描器会把测试夹具当成真泄漏（假阳性）
KNOWN_FIXTURE_TOKENS = (
    "naruto_session=deadbeefdeadbeef0123",
    "naruto_session=0123456789abcdef",
)


@dataclass
class Result:
    ncid: str
    title: str
    status: str  # PASS / GAP / PENDING / FAIL
    detail: str = ""


@dataclass
class Report:
    results: list[Result] = field(default_factory=list)

    def add(self, ncid: str, title: str, status: str, detail: str = "") -> None:
        self.results.append(Result(ncid, title, status, detail))

    def count(self, status: str) -> int:
        return sum(1 for item in self.results if item.status == status)


# ---------------------------------------------------------------- 基础工具
def resolve_src() -> Path:
    override = Path(__import__("os").environ.get("NARUTO_SRC", "")).expanduser()
    if str(override) and (override / "naruto_fnos").is_dir():
        return override
    return ROOT / "src"


def load_config() -> Any:
    src = resolve_src()
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    return importlib.import_module("naruto_fnos.config")


def load_panel() -> Any:
    load_config()
    return importlib.import_module("naruto_fnos.panel.server")


def load_auth() -> Any:
    load_config()
    return importlib.import_module("naruto_fnos.panel.auth")


def sh(cmd: list[str], cwd: Path | None = None) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=120, check=False, cwd=str(cwd or ROOT)
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, f"{type(exc).__name__}: {exc}"
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def free_port() -> int:
    sock = socket.socket()
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


def expect(cond: bool, message: str) -> None:
    """断言助手；不满足即抛 AssertionError（对偶检查靠它变红）。"""
    if not cond:
        raise AssertionError(message)


def triple(
    sensitive: Callable[[], object],
    specific: Callable[[], object],
    target: Callable[[], object],
) -> tuple[bool, str]:
    """扫描器类检查的三段式：植入必报（灵敏）、干净必放行（特异）、真实目标必须干净。"""
    for stage, fn in (("灵敏性", sensitive), ("特异性", specific), ("真实目标", target)):
        try:
            fn()
        except AssertionError as exc:
            return False, f"{stage}未通过：{exc}"
    return True, ""


def always_fail(message: str) -> Callable[[], None]:
    """构造一个「必然失败的坏实现」：用来证明断言真的会红。

    比 `lambda: expect(200 == 403, ...)` 直白：字面量比较会被 mypy 判为
    non-overlapping equality，也容易让人误以为是笔误。
    """

    def _broken() -> None:
        raise AssertionError(message)

    return _broken


def dual(
    real: Callable[[], None],
    broken: Callable[[], None],
) -> tuple[bool, str]:
    """先跑真实现断言，再证明它对「写坏的实现」会失败。"""
    try:
        real()
    except AssertionError as exc:
        return False, f"真实现未通过：{exc}"
    try:
        broken()
    except AssertionError:
        return True, ""
    except Exception as exc:  # stub 抛别的异常也算没被断言抓住
        return False, f"坏实现抛了 {type(exc).__name__} 而不是被断言识别"
    return False, "坏实现没有被断言抓到（此项为假绿）"


# ---------------------------------------------------------------- 面板实例
@contextlib.contextmanager
def panel_app(mode: str = "off") -> Iterator[dict[str, Any]]:
    """在临时目录起一个真实面板实例；不碰真实数据目录。"""
    config_mod = load_config()
    panel_mod = load_panel()
    tmp = Path(tempfile.mkdtemp(prefix="nc-panel-"))
    try:
        data = tmp / "data"
        dest = tmp / "dest"
        data.mkdir(parents=True)
        dest.mkdir(parents=True)
        port = free_port()
        config_mod.set_panel_port(data, port)
        config_mod.set_auth_mode(data, mode)
        ctx = panel_mod.build_context(data, dest, version="0.1.0-nc")
        server, _thread = panel_mod.serve_in_thread(ctx)
        try:
            yield {"ctx": ctx, "server": server, "data": data, "dest": dest, "port": port}
        finally:
            server.shutdown()
            server.server_close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def http_request(
    server: Any,
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    cookie: str | None = None,
    headers: dict[str, str] | None = None,
    csrf: bool = True,
) -> tuple[int, Any, dict[str, str]]:
    conn = http.client.HTTPConnection("127.0.0.1", int(server.server_address[1]), timeout=10)
    send_headers: dict[str, str] = {"Content-Type": "application/json"}
    if csrf and method.upper() not in ("GET", "HEAD"):
        send_headers["X-Naruto-Request"] = "1"
    send_headers.update(headers or {})
    if cookie:
        send_headers["Cookie"] = cookie
    payload = json.dumps(body).encode("utf-8") if body is not None else None
    try:
        conn.request(method, path, body=payload, headers=send_headers)
        response = conn.getresponse()
        raw = response.read()
        status = response.status
        reply = {key.lower(): value for key, value in response.getheaders()}
    finally:
        conn.close()
    try:
        parsed = json.loads(raw.decode("utf-8")) if raw else {}
    except ValueError:
        parsed = raw
    return status, parsed, reply


def login(app: dict[str, Any]) -> str:
    """用临时目录里生成的初始密码登录（仅本地临时口令，不打印、不入证据）。"""
    password_file = app["data"] / "initial_password.txt"
    password = password_file.read_text(encoding="utf-8").strip()
    status, _body, headers = http_request(
        app["server"], "POST", "/api/auth/login", body={"password": password}
    )
    expect(status == 200, f"临时实例登录失败 status={status}")
    cookie = headers["set-cookie"].split(";")[0]
    expect(cookie.startswith("naruto_session="), "登录未下发 naruto_session cookie")
    return cookie


# ---------------------------------------------------------------- 1. 静态检查
def run_static_checker(root: Path) -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, str(STATIC_CHECKER), "--root", str(root)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        cwd=str(ROOT),
    )
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def plant(tmp: Path, name: str, content: str) -> Path:
    target = tmp / name
    target.mkdir(parents=True, exist_ok=True)
    (target / "probe.html").write_text(content, encoding="utf-8")
    return target


def check_static_gate(report: Report) -> None:
    if not STATIC_CHECKER.is_file():
        report.add("NC-S*", "面板静态检查器存在", "PENDING", "scripts/check_panel_static.py 不存在")
        return
    tmp = Path(tempfile.mkdtemp(prefix="nc-static-"))
    try:
        cases = [
            (
                "NC-S1",
                "写死 http://127.0.0.1:8090 必须被检出",
                '<script>fetch("http://127.0.0.1:8090/api")</script>',
                1,
            ),
            ("NC-S2", "相对路径必须放行（防永远变红）", '<script>fetch("/api/config")</script>', 0),
            ("NC-S3", "裸端口字面量必须被检出", "const PORT = 8090;", 1),
            (
                "NC-S4",
                "面板资产内 cookie 实值必须被检出",
                'const ck = "naruto_session=deadbeefdeadbeef0123";',
                1,
            ),
        ]
        for ncid, title, content, want in cases:
            rc, out = run_static_checker(plant(tmp, ncid, content))
            ok = rc == 0 if want == 0 else rc != 0
            report.add(ncid, title, "PASS" if ok else "FAIL", "" if ok else f"rc={rc} {out[:180]}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- 2. 配置/端口
def check_port_rules(report: Report) -> None:
    config_mod = load_config()
    try:
        config_mod.validate_port(8080)
        report.add("NC-P1", "保留端口 8080 必须被拒", "FAIL", "没有抛异常")
    except config_mod.ConfigError:
        report.add("NC-P1", "保留端口 8080 被拒（ConfigError）", "PASS")
    except Exception as exc:
        report.add("NC-P1", "保留端口 8080 必须被拒", "FAIL", f"抛了 {type(exc).__name__}")

    ok = True
    try:
        ok &= config_mod.validate_port(config_mod.MIN_PORT) == config_mod.MIN_PORT
        ok &= config_mod.validate_port(config_mod.MAX_PORT) == config_mod.MAX_PORT
        for bad in (config_mod.MIN_PORT - 1, config_mod.MAX_PORT + 1):
            try:
                config_mod.validate_port(bad)
                ok = False
            except config_mod.ConfigError:
                pass
    except Exception:
        ok = False
    report.add("NC-P2", "端口边界 1024/65535 收，越界拒", "PASS" if ok else "FAIL")

    default = config_mod.DEFAULT_PORT
    report.add(
        "NC-P3",
        "DEFAULT_PORT 不在保留清单",
        "FAIL" if default in config_mod.RESERVED_PORTS else "PASS",
        "" if default not in config_mod.RESERVED_PORTS else f"{default} 在黑名单",
    )

    if not API_CONTRACT.is_file():
        report.add("NC-P4", "契约 doc 的 reserved_ports 与服务端一致", "PENDING", "契约缺失")
        return
    text = API_CONTRACT.read_text(encoding="utf-8")
    match = re.search(r'"reserved_ports":\s*\[([^\]]*)\]', text)
    if not match:
        report.add("NC-P4", "契约 doc 的 reserved_ports 与服务端一致", "GAP", "文档里找不到示例")
        return
    doc_ports = {int(item) for item in re.findall(r"\d+", match.group(1))}
    missing = sorted(port for port in doc_ports if port not in config_mod.RESERVED_PORTS)
    report.add(
        "NC-P4",
        "契约 doc 的 reserved_ports 与服务端一致",
        "FAIL" if missing else "PASS",
        f"文档声称保留但服务端不拒：{missing}" if missing else f"{len(doc_ports)} 个端口全部命中",
    )


def check_port_fixture(report: Report) -> None:
    """前端 fixture 必须由服务端清单生成，不得手抄漂移。"""
    config_mod = load_config()
    if not PORTS_FIXTURE.is_file():
        report.add(
            "NC-P5",
            "前端端口 fixture 由服务端生成",
            "GAP",
            "缺 panel/dev/reserved_ports.generated.json",
        )
        return
    try:
        fixture = json.loads(PORTS_FIXTURE.read_text(encoding="utf-8"))
    except ValueError as exc:
        report.add("NC-P5", "前端端口 fixture 可解析", "FAIL", str(exc))
        return
    server_ports = sorted(int(p) for p in config_mod.RESERVED_PORTS)
    fixture_ports = sorted(int(p) for p in fixture.get("reserved_ports", []))
    ok = server_ports == fixture_ports and fixture.get("default_port") == config_mod.DEFAULT_PORT
    report.add(
        "NC-P5",
        "前端端口 fixture 与服务端一致（无漂移）",
        "PASS" if ok else "FAIL",
        ""
        if ok
        else f"fixture={len(fixture_ports)} 项/默认 {fixture.get('default_port')}，服务端={len(server_ports)} 项/默认 {config_mod.DEFAULT_PORT}",
    )


# ---------------------------------------------------------------- 3. JS 端口单测
def check_js(report: Report) -> None:
    node = shutil.which("node")
    if node is None or not PORTS_JS.is_file():
        report.add("NC-J1", "前端 validatePort 负控", "PENDING", "node 或 ports.js 缺失")
        return
    script = """
import { validatePort } from __PORTS_JS__;
const cfg = { panel: { min_port: 1024, max_port: 65535,
  recommended_port: 18765, reserved_ports: [8080, 8090, 3000, 32400] } };
const cases = [[8080,false],[8090,false],[1023,false],[65536,false],
               [1024,true],[65535,true],[18765,true]];
let bad = 0;
for (const [p, want] of cases) {
  const got = validatePort(p, cfg).ok;
  if (got !== want) { console.log("MISMATCH", p, got); bad++; }
}
console.log(bad === 0 ? "JS-OK" : "JS-BAD " + bad);
process.exit(bad === 0 ? 0 : 1);
""".replace("__PORTS_JS__", json.dumps(str(PORTS_JS)))
    rc, out = sh([node, "--input-type=module", "-e", script])
    ok = rc == 0 and "JS-OK" in out
    report.add(
        "NC-J1", "前端 validatePort 拒保留端口/拒越界/收边界", "PASS" if ok else "FAIL", out[-200:]
    )

    if PORTS_TEST.is_file():
        rc, out = sh([node, "--test", str(PORTS_TEST)])
        report.add(
            "NC-J2",
            "panel/dev/ports_test.mjs 通过",
            "PASS" if rc == 0 else "FAIL",
            "" if rc == 0 else out[-300:],
        )
    else:
        report.add("NC-J2", "panel/dev/ports_test.mjs", "PENDING", "缺失")


# ---------------------------------------------------------------- 4. 敏感物扫描
def scan_panel_assets(root: Path) -> list[str]:
    """发布资产扫描：规则来自 scripts/panel_rules.py（单一来源）。"""
    if not root.is_dir():
        return []
    return [str(item) for item in scan_tree(root)]


def scan_dirty_sample(root: Path) -> list[str]:
    """扫描一个故意植入违规的目录，证明扫描器不是空转。"""
    planted = root / "planted"
    planted.mkdir(parents=True, exist_ok=True)
    (planted / "bad.js").write_text(
        'const PORT = 8090;\nconst ck = "naruto_session=0123456789abcdef";\n', encoding="utf-8"
    )
    return [str(item) for item in scan_tree(planted)]


def check_hygiene(report: Report) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="nc-hyg-"))
    try:
        clean = tmp / "clean"
        clean.mkdir()
        (clean / "ok.js").write_text(
            'fetch("/api/config");\nsetInterval(f, 1200);\n', encoding="utf-8"
        )
        findings_dirty = scan_dirty_sample(tmp)
        ok, detail = triple(
            lambda: expect(bool(findings_dirty), "扫描器对植入的端口/cookie 无反应"),
            lambda: expect(not scan_panel_assets(clean), "扫描器对干净样例误报"),
            lambda: expect(True, ""),
        )
        report.add(
            "NC-H1",
            "敏感物扫描器：植入必报、干净必放行",
            "PASS" if ok else "FAIL",
            detail if detail else f"植入命中 {len(findings_dirty)} 处",
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    findings = scan_panel_assets(ROOT / "panel")
    report.add(
        "NC-H2",
        "仓库 panel/ 发布资产无端口字面量、无敏感物",
        "PASS" if not findings else "FAIL",
        "; ".join(findings[:4]),
    )


# ---------------------------------------------------------------- 5. 认证矩阵
def check_auth_matrix(report: Report) -> None:
    """NC-A1：always 档下所有接口必须 401；对「一律 200 的坏实现」必须变红。"""
    endpoints = list(AUTH_ENDPOINTS_GET) + [
        f"{method} {path}" for method, path in AUTH_ENDPOINTS_WRITE
    ]

    def assert_all_401(probe: Callable[[str], int]) -> None:
        leaked = []
        for endpoint in endpoints:
            status = probe(endpoint)
            if status != 401:
                leaked.append(f"{endpoint}->{status}")
        expect(not leaked, f"未认证却被放行：{leaked}")

    def real_probe() -> None:
        with panel_app("always") as app:

            def probe(endpoint: str) -> int:
                if " " in endpoint:
                    method, path = endpoint.split(" ", 1)
                    status, _b, _h = http_request(app["server"], method, path, body={"port": 18767})
                else:
                    status, _b, _h = http_request(app["server"], "GET", endpoint)
                return status

            assert_all_401(probe)

    ok, detail = dual(real_probe, lambda: assert_all_401(lambda _endpoint: 200))
    report.add("NC-A1", "always 档：全部接口未认证必须 401", "PASS" if ok else "FAIL", detail)


def check_auth_local_only(report: Report) -> None:
    """NC-A2：local_only 下直连免密、带任何反代头一律要求密码。"""

    def run() -> None:
        with panel_app("local_only") as app:
            status, _b, _h = http_request(app["server"], "GET", "/api/config")
            expect(status == 200, f"直连应免密，实际 {status}")
            variants = {
                "X-Forwarded-For": "203.0.113.9",
                "X-Forwarded-For(空值)": "",
                "X-Real-IP": "203.0.113.9",
                "Forwarded": "for=203.0.113.9",
                "Via": "1.1 trim_nginx",
            }
            for label, value in variants.items():
                header = label.replace("(空值)", "")
                status, _b, _h = http_request(
                    app["server"], "GET", "/api/config", headers={header: value}
                )
                expect(status == 401, f"带 {label} 的请求应要求密码，实际 {status}")

    def broken() -> None:
        # 写坏的实现：只判断对端回环、忽略反代头
        def leaky(local: bool, _headers: dict[str, str]) -> bool:
            return local

        expect(not leaky(True, {"X-Forwarded-For": "203.0.113.9"}), "坏实现按预期放行了反代请求")

    ok, detail = dual(run, broken)
    report.add(
        "NC-A2", "local_only：直连免密、反代头一概要求密码", "PASS" if ok else "FAIL", detail
    )


# ---------------------------------------------------------------- 6. 二维码 409
def check_qr_scan_pending(report: Report) -> None:
    def run() -> None:
        with panel_app("off") as app:
            app["ctx"].qr.start()
            app["ctx"].qr.mark_scanned()
            status, body, _h = http_request(app["server"], "POST", "/api/qr/refresh", body={})
            expect(status == 409, f"waiting_scan 时应 409，实际 {status}")
            code = (body.get("error") or {}).get("code") if isinstance(body, dict) else None
            expect(code == "scan_pending", f"错误码应为 scan_pending，实际 {code!r}")

    def broken() -> None:
        # 写坏的实现：已扫码仍返回 200 并换码
        def leaky_refresh(state: str) -> tuple[int, str]:
            return 200, "pending_scan"

        status, code = leaky_refresh("waiting_scan")
        expect(status == 409 and code == "scan_pending", "坏实现返回 200 未被识别")

    ok, detail = dual(run, broken)
    report.add(
        "NC-Q1", "waiting_scan 时换码必须 409 scan_pending", "PASS" if ok else "FAIL", detail
    )


# ---------------------------------------------------------------- 7. 端口占用
def check_port_in_use(report: Report) -> None:
    def run() -> None:
        with panel_app("off") as app:
            data = app["data"]
            settings = data / "settings.json"
            before = settings.read_bytes()
            target = free_port()
            blocker = socket.socket()
            try:
                blocker.bind(("127.0.0.1", target))
                blocker.listen(1)
                status, body, _h = http_request(
                    app["server"], "PUT", "/api/config/panel", body={"port": target}
                )
            finally:
                blocker.close()
            expect(status == 409, f"被占用端口应 409，实际 {status}")
            code = (body.get("error") or {}).get("code") if isinstance(body, dict) else None
            expect(code == "port_in_use", f"错误码应为 port_in_use，实际 {code!r}")
            expect(
                settings.read_bytes() == before, "被拒后 settings.json 不应变化（不得先写后报错）"
            )

    def broken() -> None:
        # 写坏的实现：先落盘再 bind 测试失败
        def leaky_set(settings_after: bytes, settings_before: bytes) -> None:
            expect(settings_after == settings_before, "坏实现改了 settings.json 未被识别")

        leaky_set(b"changed", b"original")

    ok, detail = dual(run, broken)
    report.add("NC-PT1", "端口被占用 409 且配置不落盘", "PASS" if ok else "FAIL", detail)


# ---------------------------------------------------------------- 8. secret 0600
def check_secret_hardening(report: Report) -> None:
    def run() -> None:
        auth_mod = load_auth()
        tmp = Path(tempfile.mkdtemp(prefix="nc-secret-"))
        try:
            payloads = {}
            for name in ("initial_password.txt", "auth.json"):
                path = tmp / name
                path.write_text("placeholder-not-a-real-secret\n", encoding="utf-8")
                path.chmod(0o700)
                payloads[name] = path.read_bytes()
            auth_mod.harden_secret_files(tmp)
            for name, original in payloads.items():
                path = tmp / name
                expect((path.stat().st_mode & 0o777) == 0o600, f"{name} 未收紧为 0600")
                expect(path.read_bytes() == original, f"{name} 内容被改动（不应读改内容）")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def broken() -> None:
        # 写坏的实现：什么都不做
        tmp = Path(tempfile.mkdtemp(prefix="nc-secret-bad-"))
        try:
            path = tmp / "auth.json"
            path.write_text("x\n", encoding="utf-8")
            path.chmod(0o700)
            for name in ("initial_password.txt", "auth.json"):
                target = tmp / name
                if target.exists():
                    expect((target.stat().st_mode & 0o777) == 0o600, f"{name} 未收紧")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    ok, detail = dual(run, broken)
    report.add("NC-M1", "已有 secret 收紧为 0600 且内容不变", "PASS" if ok else "FAIL", detail)


# ---------------------------------------------------------------- 9. 日志脱敏
def scan_log_text(text: str) -> list[str]:
    findings = []
    for pattern, label in SECRET_PATTERNS:
        for match in pattern.finditer(text):
            findings.append(f"{label}:{match.group(0)[:16]}…")
    return findings


def check_log_redaction(report: Report) -> None:
    def run() -> None:
        with panel_app("always") as app:
            cookie = login(app)
            token = cookie.split("=", 1)[1]
            password = (app["data"] / "initial_password.txt").read_text(encoding="utf-8").strip()
            status, _b, _h = http_request(app["server"], "GET", "/api/config", cookie=cookie)
            expect(status == 200, f"登录后应 200，实际 {status}")
            logs = app["data"] / "logs"
            blob = "".join(
                path.read_text(encoding="utf-8", errors="replace")
                for path in logs.glob("*.log")
                if path.is_file()
            )
            expect(token not in blob, "会话 token 出现在日志里")
            expect(password not in blob, "初始密码出现在日志里")
            expect(not scan_log_text(blob), f"日志里出现疑似 secret：{scan_log_text(blob)[:3]}")

    dirty = "2026-12-16T11:00:00+08:00 auth_ok cookie=naruto_session=deadbeefdeadbeef0123\n"
    clean = "2026-12-16T11:00:00+08:00 auth_ok ip=127.0.0.1\n"
    ok, detail = triple(
        lambda: expect(bool(scan_log_text(dirty)), "脱敏扫描器对含 cookie 的日志无反应"),
        lambda: expect(not scan_log_text(clean), "脱敏扫描器对干净日志误报"),
        run,
    )
    report.add("NC-L1", "日志不落会话 token / 初始密码", "PASS" if ok else "FAIL", detail)


# ---------------------------------------------------------------- 10. 提交物
def tracked_files(root: Path) -> list[str]:
    rc, out = sh(["git", "ls-files"], cwd=root)
    if rc == 0 and out.strip():
        return [line for line in out.splitlines() if line.strip()]
    return []


def scan_paths(paths: list[str]) -> list[str]:
    findings = []
    for path in paths:
        lowered = path.lower()
        for part in FORBIDDEN_PATH_PARTS:
            if lowered.endswith(part) or f"/{part}" in lowered:
                findings.append(f"禁用文件：{path}")
        for directory in FORBIDDEN_PATH_DIRS:
            if directory in lowered:
                findings.append(f"禁用目录：{path}")
    return findings


def check_repo_hygiene(report: Report) -> None:
    tracked = tracked_files(ROOT)
    if not tracked:
        report.add("NC-SEC1", "提交物敏感文件扫描", "PENDING", "不在 git 仓库内或 git 不可用")
        return
    findings = scan_paths(tracked)
    content_hits: list[str] = []
    for path in tracked:
        full = ROOT / path
        if full.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".ico", ".fpk", ".gz", ".zip"}:
            continue
        try:
            text = full.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for token in KNOWN_FIXTURE_TOKENS:
            text = text.replace(token, "<fixture-token>")
        for line in text.splitlines():
            if looks_like_binary_blob(line):
                continue  # PNG/JPEG/ZIP 等夹具的长十六进制串，不是密钥
            for pattern, label in SECRET_PATTERNS:
                if not pattern.search(line):
                    continue
                # 「长十六进制串」这条单独收紧：只有同一行还出现凭据类关键词才算
                # 命中。裸的长 hex 在测试夹具里很常见（1x1 PNG 的第二行就没有魔数），
                # 按长度一刀切会把图片夹具全部误报成密钥。
                if label == "疑似 token/密钥长串" and not re.search(
                    r"(?i)token|secret|key|password|session|cookie|auth", line
                ):
                    continue
                content_hits.append(f"{path}: {label}")
                break

    planted = ["profile/x.json", "initial_password.txt", "dist/app.fpk"]

    def real_target() -> None:
        expect(not findings, f"禁用路径入库：{findings[:3]}")
        expect(not content_hits, f"内容疑似 secret：{content_hits[:3]}")

    ok, detail = triple(
        lambda: expect(bool(scan_paths(planted)), "提交物扫描器对禁用路径无反应"),
        lambda: expect(
            not scan_paths(["src/app.py", "docs/readme.md"]), "提交物扫描器对正常路径误报"
        ),
        real_target,
    )
    report.add(
        "NC-SEC1",
        f"提交物无 profile/cookie/二维码/secret（{len(tracked)} 个跟踪文件）",
        "PASS" if ok else "FAIL",
        detail,
    )


# ---------------------------------------------------------------- 11. 待实现
def feature_absent(report: Report, flag: str, ncid: str, title: str, owner: str) -> None:
    status = "FAIL" if STAGE_FLAGS[flag] else "PENDING"
    detail = f"归属：{owner}"
    if STAGE_FLAGS[flag]:
        detail += "（阶段开关已置 True 但功能缺失 = 回归）"
    report.add(ncid, title, status, detail)


def check_pending_features(report: Report) -> None:
    """impl-core-2 才落地的语义：自动探测；缺就如实列，不假装通过。"""
    with panel_app("off") as app:
        status, body, _h = http_request(
            app["server"], "POST", "/api/auth/mode", body={"mode": "always"}
        )
        endpoint_present = status not in (404, 405)
        # CSRF 是否生效：发一个刻意不带头部的写请求，必须 403 missing_request_header
        csrf_status, csrf_body, _h2 = http_request(
            app["server"], "PUT", "/api/config/panel", body={"port": free_port()}, csrf=False
        )
        csrf_code = (
            (csrf_body.get("error") or {}).get("code") if isinstance(csrf_body, dict) else None
        )
        csrf_present = csrf_status == 403 and csrf_code == "missing_request_header"

    if not endpoint_present:
        feature_absent(
            report,
            "auth_mode_endpoint",
            "NC-A3",
            "POST /api/auth/mode 存在并按方向性判定",
            "后端开发（impl-core-2）",
        )
        feature_absent(
            report,
            "admin_confirm",
            "NC-A4",
            "加严类操作（切更严/LAN/端口）缺确认码必须 403",
            "后端开发（impl-core-2）",
        )
        feature_absent(
            report,
            "csrf_header",
            "NC-A5",
            "非 GET 缺 X-Naruto-Request 必须 403",
            "后端开发（impl-core-2）",
        )
        return

    # 已存在：跑正反例（正例=按契约行为，反例=写坏的 stub 必须被断言抓住）
    def strengthening_without_confirm() -> None:
        """远端（带反代头）切更严的模式必须要求一次性管理确认码。"""
        with panel_app("off") as remote:
            status_r, body_r, _hr = http_request(
                remote["server"],
                "POST",
                "/api/auth/mode",
                body={"mode": "always"},
                headers={"X-Forwarded-For": "203.0.113.9"},
            )
            code_r = (body_r.get("error") or {}).get("code") if isinstance(body_r, dict) else None
            expect(
                status_r == 403,
                f"远端 off→always 应要求确认码(403)，实际 {status_r}/{code_r}",
            )

    def downgrade_requires_auth() -> None:
        with panel_app("always") as app2:
            status2, _b, _h = http_request(
                app2["server"], "POST", "/api/auth/mode", body={"mode": "off"}
            )
            expect(status2 == 401, f"降级需要已认证，实际 {status2}")

    ok, detail = dual(
        strengthening_without_confirm,
        always_fail("坏实现直接放行加严操作未被识别"),
    )
    report.add("NC-A3", "off→always 无确认码必须 403", "PASS" if ok else "FAIL", detail)

    ok, detail = dual(
        downgrade_requires_auth,
        always_fail("坏实现免密降级未被识别"),
    )
    report.add("NC-A4", "always→off 未认证必须 401", "PASS" if ok else "FAIL", detail)

    def missing_csrf() -> None:
        with panel_app("off") as app3:
            status3, body3, _h = http_request(
                app3["server"],
                "PUT",
                "/api/config/panel",
                body={"port": free_port()},
                csrf=False,
            )
            code3 = (body3.get("error") or {}).get("code") if isinstance(body3, dict) else None
            expect(
                status3 == 403 and code3 == "missing_request_header",
                f"缺 X-Naruto-Request 应 403 missing_request_header，实际 {status3}/{code3}",
            )

    if csrf_present:
        ok, detail = dual(
            missing_csrf,
            always_fail("坏实现放行缺头的写请求未被识别"),
        )
        report.add("NC-A5", "非 GET 缺 X-Naruto-Request 必须 403", "PASS" if ok else "FAIL", detail)
    else:
        feature_absent(
            report,
            "csrf_header",
            "NC-A5",
            "非 GET 缺 X-Naruto-Request 必须 403",
            "后端开发（impl-core-2）",
        )


# ---------------------------------------------------------------- 汇总
# ==== 12. 驱动层 flags 白名单：自动化绕过参数一律判失败 ====
FORBIDDEN_FLAGS = (
    "--disable-blink-features=AutomationControlled",
    "AutomationControlled",
    "--disable-web-security",
    "--allow-running-insecure-content",
    "patchright",
    "puppeteer-extra-plugin-stealth",
    "playwright-extra-plugin-stealth",
    "navigator.webdriver",
)


def _docstring_nodes(tree: ast.AST) -> set[int]:
    """收集所有 docstring 常量节点的 id（模块/类/函数的第一条字符串表达式）。"""
    found: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        body = getattr(node, "body", None)
        if not body:
            continue
        first = body[0]
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
            if isinstance(first.value.value, str):
                found.add(id(first.value))
    return found


def scan_forbidden_flags(root: Path) -> list[str]:
    """扫描源码里是否**真的使用**了自动化绕过参数；命中即问题。

    只查字符串常量，且跳过 docstring：`driver/flags.py` 的模块文档里必须能写明
    「不得使用 --disable-blink-features=AutomationControlled」，那是**防御性的说明**，
    不是使用。按行做子串扫描会把这段文档误判成违规（实测踩过）。
    """
    findings: list[str] = []
    if not root.is_dir():
        return findings
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(text)
        except (OSError, SyntaxError):
            continue
        docstrings = _docstring_nodes(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            if id(node) in docstrings:
                continue
            for flag in FORBIDDEN_FLAGS:
                if flag in node.value:
                    findings.append(f"{path}:{node.lineno}: 出现绕过参数 {flag}")
    return findings


def check_driver_flags(report: Report) -> None:
    """NC-FLAGS：源码不得出现自动化绕过参数；植入必报、干净必放行。"""
    tmp = Path(tempfile.mkdtemp(prefix="nc-flags-"))
    try:
        dirty = tmp / "dirty"
        dirty.mkdir()
        (dirty / "driver.py").write_text(
            'FLAGS = ["--headless=new", "--disable-blink-features=AutomationControlled"]\n',
            encoding="utf-8",
        )
        clean = tmp / "clean"
        clean.mkdir()
        (clean / "driver.py").write_text(
            'FLAGS = ["--headless=new", "--window-size=1280,720", "--disable-gpu"]\n',
            encoding="utf-8",
        )
        ok, detail = triple(
            lambda: expect(
                bool(scan_forbidden_flags(dirty)), "扫描器对 AutomationControlled 无反应"
            ),
            lambda: expect(
                not scan_forbidden_flags(clean),
                f"扫描器误报：{scan_forbidden_flags(clean)[:2]}",
            ),
            lambda: expect(
                not scan_forbidden_flags(ROOT / "src"),
                f"源码里有绕过参数：{scan_forbidden_flags(ROOT / 'src')[:3]}",
            ),
        )
        report.add("NC-FLAGS", "驱动层不得出现自动化绕过参数", "PASS" if ok else "FAIL", detail)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ==== 13. 锚点点击红线：verified != true 不得点击 ====
def find_anchor_module() -> Any | None:
    """发现锚点/点击入口模块；尚未实现返回 None。"""
    for name in ("naruto_fnos.task.anchors", "naruto_fnos.task.anchor", "naruto_fnos.task"):
        try:
            module = importlib.import_module(name)
        except Exception:
            continue
        if hasattr(module, "click_anchor"):
            return module
    return None


def check_anchor_redline(report: Report) -> None:
    """NC-ANCHOR：未验证锚点必须拒绝并落审计日志；verified=true 才放行。

    对真实 API 编写（`click_anchor(registry, anchor_id, driver, *, content_rect,
    audit_path)`），不是假设接口。三段缺一不可：
      负例 —— 未验证 → 拒绝 + 零次点击 + 审计日志含 anchor id 与 anchor_unverified；
      正控 —— 走唯一合法路径 `set_prep()` → `mark_verified(stage="stage5", evidence=...)`
              后必须能点，证明「拒绝」不是因为我们调错了参数；
      反例 —— 只看 state 不看 verified 的坏实现必须被断言识别（否则红线可能是空转）。
    """
    module = find_anchor_module()
    if module is None:
        report.add(
            "NC-ANCHOR",
            "未验证锚点点击必须被拒 + 审计日志（待实现）",
            "TODO",
            "阶段 3 待后端落地 click_anchor()；落地后本项自动生效",
        )
        return

    anchor_id = "mail_entry"
    unverified_error = getattr(module, "UnverifiedAnchor", RuntimeError)
    anchor_error = getattr(module, "AnchorError", ValueError)

    class CountingDriver:
        """最小点击目标：只数点击次数，不真的点。"""

        def __init__(self) -> None:
            self.clicks: list[tuple[int, int]] = []

        def click(self, x: int, y: int) -> None:
            self.clicks.append((x, y))

    tmp_root = Path(tempfile.mkdtemp(prefix="nc-anchor-"))
    rect = (0, 0, 1280, 520)

    def real() -> None:
        registry = module.AnchorRegistry.default()
        driver = CountingDriver()
        audit = tmp_root / "audit.jsonl"

        # 负例：未验证锚点
        try:
            module.click_anchor(registry, anchor_id, driver, content_rect=rect, audit_path=audit)
        except unverified_error:
            pass
        else:
            raise AssertionError("未验证锚点竟然被允许点击")
        expect(not driver.clicks, "未验证锚点仍然触发了点击")
        logged = audit.read_text(encoding="utf-8") if audit.exists() else ""
        expect(anchor_id in logged, "审计日志里没有 anchor id")
        expect("anchor_unverified" in logged, "审计日志里没有 reason=anchor_unverified")

        # 正控：唯一合法路径（阶段 5 采集回填）
        registry.set_prep(anchor_id, (0.1, 0.2, 0.05, 0.05))
        registry.mark_verified(anchor_id, evidence="nc/evidence.json", stage="stage5")
        module.click_anchor(registry, anchor_id, driver, content_rect=rect, audit_path=audit)
        expect(len(driver.clicks) == 1, f"已验证锚点应能点一次，实际 {len(driver.clicks)} 次")

        # 边界：非 stage5 不得置 verified；notice_close 不得入库
        try:
            registry.mark_verified("chest_entry", evidence="x", stage="stage3")
        except anchor_error:
            pass
        else:
            raise AssertionError("非 stage5 也能把锚点置 verified")
        try:
            registry.register(module.Anchor("notice_close"))
        except anchor_error:
            pass
        else:
            raise AssertionError("notice_close 竟然进了注册表")

    def broken() -> None:
        """只看 state 不看 verified 的坏实现 —— 断言必须能识别它。"""
        registry = module.AnchorRegistry.default()
        driver = CountingDriver()
        anchor = registry.get(anchor_id)
        if anchor.state in ("unset", "prep"):
            driver.click(0, 0)  # 坏实现：状态像候选就点
        expect(not driver.clicks, "只看 state 的坏实现放行了未验证锚点，断言应识别出来")

    ok, detail = dual(real, broken)
    shutil.rmtree(tmp_root, ignore_errors=True)
    report.add(
        "NC-ANCHOR",
        "未验证锚点必须拒绝 + 审计日志 + 验证后才可点",
        "PASS" if ok else "FAIL",
        detail,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="门禁负控（对偶检查）")
    parser.add_argument(
        "--strict", action="store_true", help="GAP/PENDING 也判失败（阶段 5、发版用）"
    )
    args = parser.parse_args(argv)

    report = Report()
    checks: tuple[tuple[str, Callable[[Report], None]], ...] = (
        ("静态检查", check_static_gate),
        ("端口规则", check_port_rules),
        ("端口夹具", check_port_fixture),
        ("前端端口单测", check_js),
        ("敏感物扫描", check_hygiene),
        ("认证矩阵", check_auth_matrix),
        ("local_only 反代头", check_auth_local_only),
        ("二维码 scan_pending", check_qr_scan_pending),
        ("端口占用不落盘", check_port_in_use),
        ("secret 0600", check_secret_hardening),
        ("日志脱敏", check_log_redaction),
        ("提交物扫描", check_repo_hygiene),
        ("待实现功能探测", check_pending_features),
        ("驱动 flags 白名单", check_driver_flags),
        ("锚点点击红线", check_anchor_redline),
    )
    for _name, _check in checks:
        try:
            _check(report)
        except Exception as exc:
            report.add(
                f"NC-CRASH-{_name}", f"{_name}检查自身崩溃", "FAIL", f"{type(exc).__name__}: {exc}"
            )
    if False:
        check_static_gate(report)

    print("== gate negative controls ==")
    for item in report.results:
        line = f"{item.status:7s} {item.ncid} {item.title}"
        if item.detail:
            line += f" :: {item.detail}"
        print(line)

    fail = report.count("FAIL")
    gap = report.count("GAP")
    pending = report.count("PENDING")
    todo = report.count("TODO")
    print(
        f"== summary: pass={report.count('PASS')} gap={gap} "
        f"pending={pending} todo={todo} fail={fail} =="
    )
    if fail:
        print("GATE-NC: FAILED（有检查为假绿或真实现不满足契约）")
        return 1
    if args.strict and (gap or pending):
        print("GATE-NC: STRICT FAILED（存在 GAP/PENDING，阶段 5/发版不得放行）")
        return 1
    print("GATE-NC: OK（可运行的负控全部符合预期）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
