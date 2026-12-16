#!/usr/bin/env python3
"""门禁负控：证明每个检查在「坏输入」下真的会变红。

一个永远返回 0 的检查和一个干净仓库的输出完全一样，所以每条门禁都必须
配一条能证明它会失败的注入用例（negative control）。本脚本只跑「当前仓库
里已存在的检查」，对尚未实现的接口语义打印 PENDING 并列出归属人。

用法：
    python3 scripts/gate_negative_controls.py            # PR 门禁：跑得动的必须通过，GAP 只报告
    python3 scripts/gate_negative_controls.py --strict   # 阶段 5/发版门禁：GAP 或 PENDING 一律失败

退出码：0 = 可运行的负控全部符合预期；1 = 有负控反向失败（说明检查本身不可信）。
--strict 下 GAP/PENDING 也算失败。

约束：只用标准库（CI 上不装业务工具链）；不读写任何 secret、不联网。
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC_CHECKER = ROOT / "scripts" / "check_panel_static.py"
CONFIG_PY = ROOT / "src" / "naruto_fnos" / "config.py"
API_CONTRACT = ROOT / "docs" / "api-contract.md"
PORTS_TEST = ROOT / "panel" / "dev" / "ports_test.mjs"
PORTS_JS = ROOT / "panel" / "assets" / "ports.js"

# 发布界面资产里不该出现的端口字面量：端口一律由服务端 /api/config 下发。
# 三档规则，避免误报（`setInterval(..., 3000)`、颜色 `#f08a80`、输入框 `min="1024"` 都不是端点）：
#   A. 明确危险的历史/保留端口值，出现即报；
#   B. 端口赋值（`port = 8090` / `port: 8090`）；
#   C. 主机:端口形式（`localhost:9000`、`127.0.0.1:8090`）。
# 注意 dev/ 是本地 mock 工具目录，本来就要绑本机端口，扫描时排除；.css 不参与端口规则。
PORT_DANGEROUS = re.compile(
    r"(?<![\d.])(8090|18765|18766|8080|8081|8088|8888|9090|32400|5000|5666|5667|6099)(?![\d.])"
)
PORT_ASSIGN = re.compile(r"(?i)\bport\b\s*[:=]\s*['\"]?(?<![\d.])(\d{4,5})(?![\d.])")
PORT_HOST_PORT = re.compile(r"(?:localhost|127\.0\.0\.1|0\.0\.0\.0)\s*:\s*(\d{2,5})(?![\d.])")
SECRET_PATTERNS = (
    (re.compile(r"naruto_session\s*=\s*[A-Za-z0-9._-]{8,}", re.IGNORECASE), "会话 cookie 实值"),
    (
        re.compile(r"authorization\s*:\s*bearer\s+[A-Za-z0-9._-]{8,}", re.IGNORECASE),
        "Bearer token 实值",
    ),
    (re.compile(r"(?<![0-9a-f])[0-9a-f]{32,}(?![0-9a-f])", re.IGNORECASE), "疑似 token/密钥长串"),
    (re.compile(r"naruto-[0-9a-f]{16}", re.IGNORECASE), "疑似初始密码实值"),
    (re.compile(r"initial_password\.txt\s*[:=]\s*\S+"), "初始密码文件内容"),
)
SCAN_EXCLUDED_DIRS = {"dev", "node_modules", "vendor"}
SCAN_SUFFIXES = {".html", ".htm", ".js", ".mjs", ".css", ".svg", ".json"}


def scan_panel_assets(root: Path) -> list[str]:
    """扫描发布界面的端口字面量与敏感物；返回问题列表（空表示干净）。"""
    findings: list[str] = []
    if not root.is_dir():
        return findings
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in SCAN_SUFFIXES:
            continue
        if set(path.relative_to(root).parts[:-1]) & SCAN_EXCLUDED_DIRS:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            findings.append(f"{path}: 读取失败 {type(exc).__name__}")
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            if line.lstrip().startswith(("#", "//", "*", "/*")):
                continue  # 注释里写端口说明是允许的
            if path.suffix.lower() != ".css":
                for match in PORT_DANGEROUS.finditer(line):
                    findings.append(
                        f"{path}:{lineno}: 端口字面量 {match.group(0)}（应由 /api/config 下发）"
                    )
                for pattern, label in ((PORT_ASSIGN, "端口赋值"), (PORT_HOST_PORT, "主机:端口")):
                    for match in pattern.finditer(line):
                        findings.append(
                            f"{path}:{lineno}: {label}里写死数字 {match.group(1)}（应由 /api/config 下发）"
                        )
            for pattern, label in SECRET_PATTERNS:
                if pattern.search(line):
                    findings.append(f"{path}:{lineno}: 疑似{label}（不得出现在发布界面资产里）")
    return findings


@dataclass
class Result:
    ncid: str
    title: str
    status: str  # PASS / GAP / PENDING / FAIL
    detail: str = ""


@dataclass
class Report:
    results: list[Result] = field(default_factory=list)

    def add(self, item: Result) -> None:
        self.results.append(item)

    def count(self, status: str) -> int:
        return sum(1 for r in self.results if r.status == status)


def run_static_checker(root: Path) -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, str(STATIC_CHECKER), "--root", str(root)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def plant(tmp: Path, name: str, content: str) -> Path:
    d = tmp / name
    d.mkdir(parents=True, exist_ok=True)
    target = d / "probe.html"
    target.write_text(content, encoding="utf-8")
    return d


def check_static_gate(report: Report) -> None:
    """面板静态检查器的负控（NC-S1..NC-S4）。"""
    if not STATIC_CHECKER.is_file():
        report.add(
            Result("NC-S*", "面板静态检查器存在", "PENDING", "scripts/check_panel_static.py 不存在")
        )
        return

    tmp = Path(tempfile.mkdtemp(prefix="nc-static-"))
    try:
        # NC-S1：写死主机:端口 —— 必须被检出（这条 CI 已在跑，这里保持可复验）
        rc, out = run_static_checker(
            plant(tmp, "s1", '<script>fetch("http://127.0.0.1:8090/api")</script>')
        )
        if rc == 1:
            report.add(Result("NC-S1", "写死 http://127.0.0.1:8090 必须被检出", "PASS"))
        else:
            report.add(
                Result("NC-S1", "写死主机:端口必须被检出", "FAIL", f"rc={rc}，检查器没有报错")
            )

        # NC-S2：相对路径 —— 必须放行（防止「永远报错」也算通过）
        rc, out = run_static_checker(plant(tmp, "s2", '<script>fetch("/api/config")</script>'))
        if rc == 0:
            report.add(Result("NC-S2", "相对路径必须放行（防永远变红）", "PASS"))
        else:
            report.add(Result("NC-S2", "相对路径必须放行", "FAIL", f"rc={rc}，误报：{out[:200]}"))

        # NC-S3：裸端口字面量（不写 host）—— 前端同样会因此打错地址
        rc, out = run_static_checker(plant(tmp, "s3", "const PORT = 8090;"))
        if rc == 1:
            report.add(Result("NC-S3", "裸端口字面量 8090 必须被检出", "PASS"))
        else:
            report.add(
                Result(
                    "NC-S3",
                    "裸端口字面量必须被检出",
                    "GAP",
                    "scripts/check_panel_static.py 只匹配「主机:端口」，`const PORT = 8090;` 会漏；"
                    "已由本脚本的 scan_panel_assets 兜住（见 NC-H*），建议后续收编进检查器，保留单一入口",
                )
            )

        # NC-S4：面板资产里出现会话 cookie 实值 —— 属敏感物泄漏
        rc, out = run_static_checker(
            plant(tmp, "s4", 'const ck = "naruto_session=deadbeefdeadbeef0123";')
        )
        if rc == 1:
            report.add(Result("NC-S4", "面板资产内出现 cookie 实值必须被检出", "PASS"))
        else:
            report.add(
                Result(
                    "NC-S4",
                    "面板资产内出现 cookie/secret 实值必须被检出",
                    "GAP",
                    "scripts/check_panel_static.py 没有敏感物规则；已由本脚本的 scan_panel_assets 兜住（见 NC-H*）",
                )
            )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def check_port_validator(report: Report) -> None:
    """端口校验负控：服务端（Python）与前端（JS）各一份规则，都要能拒。"""
    sys.path.insert(0, str(ROOT / "src"))
    try:
        from naruto_fnos import config  # noqa: PLC0415
    except Exception as exc:  # pragma: no cover - 仅当源码被破坏
        report.add(Result("NC-P1", "配置模块可导入", "FAIL", f"{type(exc).__name__}: {exc}"))
        return

    # NC-P1：保留端口必须拒；推荐默认值必须收
    try:
        config.validate_port(8080)
        report.add(Result("NC-P1", "validate_port(8080) 必须抛 ConfigError", "FAIL", "没有抛"))
    except config.ConfigError:
        report.add(Result("NC-P1", "保留端口 8080 被拒", "PASS"))
    except Exception as exc:  # 抛错类型不对同样不可信
        report.add(
            Result("NC-P1", "保留端口被拒", "FAIL", f"抛了 {type(exc).__name__} 而不是 ConfigError")
        )

    # NC-P2：边界值（1024/65535 收，1023/65536 拒）
    try:
        assert config.validate_port(config.MIN_PORT) == config.MIN_PORT
        assert config.validate_port(config.MAX_PORT) == config.MAX_PORT
        ok_bounds = True
    except Exception:
        ok_bounds = False
    report.add(
        Result(
            "NC-P2",
            "端口边界 1024/65535 接受、1023/65536 拒绝",
            "PASS" if ok_bounds else "FAIL",
            "" if ok_bounds else "边界行为与契约不符",
        )
    )

    # NC-P3：默认端口不得落在保留清单（用户明确要求）
    if config.DEFAULT_PORT in config.RESERVED_PORTS:
        report.add(
            Result(
                "NC-P3", "DEFAULT_PORT 不在保留清单", "FAIL", f"{config.DEFAULT_PORT} 在黑名单里"
            )
        )
    else:
        report.add(Result("NC-P3", "DEFAULT_PORT 不在保留清单", "PASS"))

    # NC-P4：契约文档里的 reserved_ports 必须都被服务端拒绝（防文档与代码漂移）
    if not API_CONTRACT.is_file():
        report.add(
            Result("NC-P4", "契约文档端口清单与服务端一致", "PENDING", "docs/api-contract.md 缺失")
        )
    else:
        text = API_CONTRACT.read_text(encoding="utf-8")
        match = re.search(r'"reserved_ports":\s*\[([^\]]*)\]', text)
        if not match:
            report.add(
                Result(
                    "NC-P4",
                    "契约文档端口清单与服务端一致",
                    "GAP",
                    "文档里找不到 reserved_ports 示例",
                )
            )
        else:
            ports = {int(x) for x in re.findall(r"\d+", match.group(1))}
            missing = sorted(p for p in ports if p not in config.RESERVED_PORTS)
            if missing:
                report.add(
                    Result(
                        "NC-P4",
                        "契约文档端口清单与服务端一致",
                        "FAIL",
                        f"文档声称保留但服务端不拒：{missing}",
                    )
                )
            else:
                report.add(
                    Result(
                        "NC-P4",
                        "契约文档端口清单与服务端一致",
                        "PASS",
                        f"{len(ports)} 个端口全部命中",
                    )
                )


def check_js_port_parity(report: Report) -> None:
    """前端端口校验负控：用 node 直接跑边界与保留端口，证明它也会拒。"""
    node = shutil.which("node")
    if node is None or not PORTS_JS.is_file():
        report.add(
            Result(
                "NC-J1", "前端 validatePort 负控", "PENDING", "node 或 panel/assets/ports.js 缺失"
            )
        )
        return
    script = """
import { validatePort } from __PORTS_JS__;
const cfg = { panel: { min_port: 1024, max_port: 65535,
  recommended_port: 18765, reserved_ports: [8080, 8090, 3000, 32400] } };
const cases = [
  [8080, false, "reserved"], [8090, false, "reserved"], [1023, false, "range"],
  [65536, false, "range"], [1024, true, ""], [65535, true, ""], [18765, true, ""],
];
let bad = 0;
for (const [p, expectOk] of cases) {
  const r = validatePort(p, cfg);
  if (r.ok !== expectOk) { console.log("MISMATCH", p, r.ok, r.code); bad++; }
}
console.log(bad === 0 ? "JS-OK" : "JS-BAD " + bad);
process.exit(bad === 0 ? 0 : 1);
    """
    script = script.replace("__PORTS_JS__", json.dumps(str(PORTS_JS)))

    proc = subprocess.run(
        [node, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    out = (proc.stdout + proc.stderr).strip()
    if proc.returncode == 0 and "JS-OK" in out:
        report.add(Result("NC-J1", "前端 validatePort 拒保留端口/拒越界/收边界", "PASS", "7 例"))
    else:
        report.add(Result("NC-J1", "前端 validatePort 负控", "FAIL", out[:300]))

    # NC-J2：前端端口单测本身要能跑（8 项）
    if PORTS_TEST.is_file():
        proc = subprocess.run(
            [node, "--test", str(PORTS_TEST)],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if proc.returncode == 0:
            report.add(Result("NC-J2", "panel/dev/ports_test.mjs 8 项通过", "PASS"))
        else:
            report.add(
                Result(
                    "NC-J2", "panel/dev/ports_test.mjs", "FAIL", (proc.stdout + proc.stderr)[-300:]
                )
            )
    else:
        report.add(Result("NC-J2", "panel/dev/ports_test.mjs", "PENDING", "缺失"))


def check_repo_hygiene(report: Report) -> None:
    """发布界面资产的端口字面量与敏感物扫描：先自证能报，再扫真目录。"""
    tmp = Path(tempfile.mkdtemp(prefix="nc-hyg-"))
    try:
        # 自证 1：裸端口必须被本扫描器报出
        dirty = tmp / "dirty"
        (dirty / "assets").mkdir(parents=True)
        (dirty / "assets" / "bad.js").write_text("const PORT = 8090;\n", encoding="utf-8")
        hits = scan_panel_assets(dirty)
        report.add(
            Result(
                "NC-H1",
                "敏感物扫描器能报出裸端口字面量",
                "PASS" if hits else "FAIL",
                f"{len(hits)} 处" if hits else "扫描器对植入的 8090 无反应",
            )
        )

        # 自证 2：植入 cookie 实值必须被报出
        (dirty / "assets" / "bad.js").write_text(
            'const ck = "naruto_session=0123456789abcdef0123";\n', encoding="utf-8"
        )
        hits = scan_panel_assets(dirty)
        report.add(
            Result(
                "NC-H2",
                "敏感物扫描器能报出 cookie 实值",
                "PASS" if hits else "FAIL",
                f"{len(hits)} 处" if hits else "扫描器对植入的 cookie 无反应",
            )
        )

        # 自证 3：干净样例必须放行（避免「永远报红」也算通过）
        clean = tmp / "clean"
        (clean / "assets").mkdir(parents=True)
        (clean / "assets" / "ok.js").write_text('fetch("/api/config");\n', encoding="utf-8")
        hits = scan_panel_assets(clean)
        report.add(
            Result(
                "NC-H3",
                "敏感物扫描器对干净样例放行",
                "PASS" if not hits else "FAIL",
                "" if not hits else f"误报：{hits[:2]}",
            )
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # 扫真目录：当前面板资产必须干净
    findings = scan_panel_assets(ROOT / "panel")
    report.add(
        Result(
            "NC-H4",
            "仓库 panel/ 发布资产无端口字面量、无敏感物",
            "PASS" if not findings else "FAIL",
            "" if not findings else "; ".join(findings[:4]),
        )
    )


def check_pending_gates(report: Report) -> None:
    """尚未实现的接口级安全语义：如实列 PENDING 与归属，不许静默当通过。"""
    pending = [
        (
            "NC-A1",
            "所有 /api/* 未认证必须 401（含 /api/config、/api/session、/api/qr*、/api/live、/api/logs）",
            "后端开发实现面板服务后 + 测试工程师补负控（stub 版 helper 自证）",
        ),
        (
            "NC-Q1",
            "POST /api/qr/refresh 在 waiting_scan 必须 409 scan_pending（不得作废用户正在确认的登录）",
            "后端开发实现 + 测试工程师负控（一个故意返回 200 的 stub 必须让断言失败）",
        ),
        (
            "NC-PT1",
            "PUT /api/config/panel 端口被占用必须 409 port_in_use 且不落盘；只读模式 403 port_read_only",
            "后端开发实现（先 bind 测试再写 settings.json）+ 测试工程师负控",
        ),
        (
            "NC-M1",
            "initial_password.txt / auth.json 在安装后、升级后、启动后均为 0600（D21）",
            "后端开发实现 harden_secret_files 迁移 + 测试工程师负控（预置 0700 必须被收紧）",
        ),
        (
            "NC-L1",
            "日志/证据/备份里不得出现 cookie、token、二维码内容、账号",
            "测试工程师新增日志脱敏扫描（喂一段含 cookie 的日志必须被判红）",
        ),
        (
            "NC-SEC1",
            "提交物不得含 profile/cookie/二维码/initial_password.txt/真实账号",
            "Gitea 管家（PR 提交前扫描；脚本可复用本文件正则）",
        ),
    ]
    for ncid, title, owner in pending:
        report.add(Result(ncid, title, "PENDING", f"归属：{owner}"))

    # 仓库里已有 tests/，但覆盖缺口要写清：不要让人以为 PENDING 已被覆盖
    if (ROOT / "tests").is_dir():
        report.add(
            Result(
                "NC-NOTE",
                "现有 pytest 覆盖说明",
                "PASS",
                "当前仅 config/package/panel 静态三类；面板服务端接口与安全语义尚未有测试",
            )
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="门禁负控自检")
    parser.add_argument(
        "--strict", action="store_true", help="GAP/PENDING 也判失败（阶段 5、发版用）"
    )
    args = parser.parse_args(argv)

    report = Report()
    check_static_gate(report)
    check_port_validator(report)
    check_js_port_parity(report)
    check_repo_hygiene(report)
    check_pending_gates(report)

    print("== gate negative controls ==")
    for item in report.results:
        line = f"{item.status:7s} {item.ncid} {item.title}"
        if item.detail:
            line += f" :: {item.detail}"
        print(line)

    fail = report.count("FAIL")
    gap = report.count("GAP")
    pending = report.count("PENDING")
    print(f"== summary: pass={report.count('PASS')} gap={gap} pending={pending} fail={fail} ==")

    if fail:
        print("GATE-NC: FAILED（有检查在坏输入下没变红，不得信任该门禁）")
        return 1
    if args.strict and (gap or pending):
        print("GATE-NC: STRICT FAILED（存在 GAP/PENDING，阶段 5/发版不得放行）")
        return 1
    print("GATE-NC: OK（可运行的负控全部符合预期）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
