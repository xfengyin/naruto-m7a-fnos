"""面板发布资产的共享扫描规则（静态检查器与负控脚本共用，避免两处漂移）。

两档端口规则，避免误报（`setInterval(..., 1200)`、颜色 `#f08a80`、
`min="1024"` 都不是端点）：
* A. 明确危险的历史/保留端口值，出现即报；
* B. 端口赋值（`port = 8090`）与主机:端口（`localhost:9000`）。

敏感物规则用于兜住「页面里出现 secret 实值」这类静态检查器原先拦不住的情况。
"""

from __future__ import annotations

import re
from pathlib import Path

EXCLUDED_DIRS = {"dev", "node_modules", "vendor", ".git"}
SUFFIXES = {".html", ".htm", ".js", ".mjs", ".css", ".svg", ".json"}

PORT_DANGEROUS = re.compile(
    r"(?<![\d.])(8090|18765|18766|8080|8081|8088|8888|9090|32400|5000|5666|5667|6099)(?![\d.])"
)
PORT_ASSIGN = re.compile(r"(?i)\bport\b\s*[:=]\s*['\"]?(?<![\d.])(\d{4,5})(?![\d.])")
PORT_HOST_PORT = re.compile(r"(?:localhost|127\.0\.0\.1|0\.0\.0\.0)\s*:\s*(\d{2,5})(?![\d.])")

SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"naruto_session\s*=\s*[A-Za-z0-9._-]{8,}", re.I), "会话 cookie 实值"),
    (re.compile(r"authorization\s*:\s*bearer\s+[A-Za-z0-9._-]{8,}", re.I), "Bearer token 实值"),
    (re.compile(r"naruto-[0-9a-f]{16}", re.I), "疑似初始密码实值"),
    (re.compile(r"BEGIN [A-Z ]*PRIVATE KEY"), "私钥"),
    (re.compile(r"(?<![0-9a-f])[0-9a-f]{32,}(?![0-9a-f])", re.I), "疑似 token/密钥长串"),
)

# 二进制文件内容的十六进制/base64 前缀：PNG/JPEG/GIF/ZIP/PDF/gzip。
# 测试里常用「1x1 PNG 的 base64」当图片夹具，长串规则会把它误报成密钥
# （实测：tests/test_guards_admin.py 的 89504e47… 被当成 token/密钥长串）。
BINARY_MAGICS = (
    "89504e470d0a1a0a",  # PNG
    "ffd8ff",  # JPEG
    "47494638",  # GIF8
    "504b0304",  # ZIP
    "25504446",  # %PDF
    "1f8b08",  # gzip
)


def looks_like_binary_blob(line: str) -> bool:
    """行内是否出现已知二进制魔数开头的长串（用于豁免图片/压缩包夹具）。"""
    lowered = line.lower()
    return any(magic in lowered for magic in BINARY_MAGICS)


def iter_assets(root: Path) -> tuple[list[Path], list[Path]]:
    """返回 (待检查, 被豁免) 文件列表；dev/ 等开发工具目录进豁免并打印。"""
    if not root.is_dir():
        return [], []
    checked: list[Path] = []
    skipped: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in SUFFIXES:
            continue
        if set(path.relative_to(root).parts[:-1]) & EXCLUDED_DIRS:
            skipped.append(path)
        else:
            checked.append(path)
    return checked, skipped


def scan_line(path: Path, lineno: int, line: str) -> list[str]:
    """检查单行；返回问题描述（空表示没问题）。"""
    findings: list[str] = []
    stripped = line.lstrip()
    if stripped.startswith(("#", "//", "*", "/*")):
        return findings
    if path.suffix.lower() != ".css":
        for match in PORT_DANGEROUS.finditer(line):
            findings.append(f"{path}:{lineno}: 端口字面量 {match.group(0)}（应由服务端配置下发）")
        for pattern, label in ((PORT_ASSIGN, "端口赋值"), (PORT_HOST_PORT, "主机:端口")):
            for match in pattern.finditer(line):
                findings.append(
                    f"{path}:{lineno}: {label}写死 {match.group(1)}（应由服务端配置下发）"
                )
    if looks_like_binary_blob(line):
        # 整行含图片/压缩包夹具时不做长串判定；端口与其它规则照常
        return findings
    for pattern, label in SECRET_PATTERNS:
        if pattern.search(line):
            findings.append(f"{path}:{lineno}: 疑似{label}（不得出现在发布界面资产里）")
    return findings


def scan_tree(root: Path) -> list[str]:
    """扫描目录下所有发布资产，返回问题列表。"""
    findings: list[str] = []
    assets, _skipped = iter_assets(root)
    for path in assets:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            findings.append(f"{path}: 读取失败（{type(exc).__name__}）")
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            findings.extend(scan_line(path, lineno, line))
    return findings
