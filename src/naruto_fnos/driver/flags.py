"""Chromium 启动参数白名单（S2 spike 已验证的 8 条）。

红线：**不得**加入任何自动化绕过参数。团队已定：出现
`--disable-blink-features=AutomationControlled`、`excludeSwitches`、
`--enable-automation` 之外的 stealth 手段、伪造 UA 等，一律视为绕过检测 → 直接失败。
这里用白名单 + 禁止子串双重校验，调用方无法通过拼字符串绕过。
"""

from __future__ import annotations

from collections.abc import Iterable

# S2 spike 实测可用的 8 条启动参数（不含任何自动化绕过项）。
VERIFIED_FLAGS: tuple[str, ...] = (
    "--headless=new",
    "--disable-gpu",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-dev-shm-usage",
    "--disable-extensions",
    "--mute-audio",
    "--window-size=1280,720",
)

# 只要出现这些子串就拒绝启动（大小写不敏感）。
FORBIDDEN_SUBSTRINGS: tuple[str, ...] = (
    "automationcontrolled",
    "excludeswitches",
    "enable-automation",
    "stealth",
    "user-agent=",
    "disable-web-security",
    "ignore-certificate-errors",
    "remote-debugging-pipe=stealth",
)


class ForbiddenFlagError(ValueError):
    """启动参数里出现自动化绕过/不安全参数。"""


def build_flags(extra: Iterable[str] = ()) -> list[str]:
    """返回最终启动参数；`extra` 只能追加白名单内的项。"""
    requested = list(VERIFIED_FLAGS)
    for flag in extra:
        text = str(flag).strip()
        if not text:
            continue
        lowered = text.lower()
        if any(bad in lowered for bad in FORBIDDEN_SUBSTRINGS):
            raise ForbiddenFlagError(f"禁止的启动参数：{text}")
        name = lowered.split("=", 1)[0]
        allowed_names = {flag.split("=", 1)[0].lower() for flag in VERIFIED_FLAGS}
        if name not in allowed_names:
            raise ForbiddenFlagError(f"不在白名单内的启动参数：{text}")
        name = lowered.split("=", 1)[0]
        requested = [flag for flag in requested if flag.split("=", 1)[0].lower() != name]
        requested.append(text)
    return requested


def assert_no_bypass(argv: Iterable[str]) -> None:
    """对任意命令行做一次绕过检查（供启动前与测试共用）。"""
    for arg in argv:
        lowered = str(arg).lower()
        for bad in FORBIDDEN_SUBSTRINGS:
            if bad in lowered:
                raise ForbiddenFlagError(f"命令行包含禁止参数：{arg}")
