"""面板前端的静态检查（不需要浏览器，CI 直接跑）。

这些检查盯的是"会真实咬人"的几类问题，而不是样式细节：

1. 面板前端不得写死端口/地址 —— 端口由用户配置、远程经 FNOS 反代访问，
   一旦写死 8090 或 http://127.0.0.1:xxxx，换端口或反代后页面就废了。
2. app.js 用 $("id") 取的每个元素，必须在 index.html 里真实存在（防改名漏改）。
3. 不写 localStorage / sessionStorage / document.cookie —— 面板不放会话或密码。
4. 不用 innerHTML 拼数据（避免 XSS，也避免把接口字段当 HTML）。
5. 首启页保留一次性初始密码模板占位，且模板里不出现真实密码。
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / "panel"
APP_JS = PANEL / "assets" / "app.js"
API_JS = PANEL / "assets" / "api.js"
INDEX = PANEL / "index.html"
FIRST_RUN = PANEL / "first-run.html"

FRONTEND_FILES = [
    APP_JS,
    API_JS,
    INDEX,
    FIRST_RUN,
    PANEL / "login.html",
    PANEL / "assets" / "style.css",
]


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_panel_files_exist() -> None:
    for path in FRONTEND_FILES:
        assert path.is_file(), f"缺少面板文件：{path.relative_to(ROOT)}"


def test_no_hardcoded_port_or_origin() -> None:
    """端口与来源都必须是运行时值（配置接口 / 相对路径）。"""
    # 端口字面量：8090 是已弃用的占位端口，18765 是配置层的默认值，都不许写进前端
    port_literal = re.compile(r"(?<![\d.])(8090|18765|18766)(?![\d.])")
    absolute = re.compile(r"https?://(?!127\.0\.0\.1:18799)")  # 仅允许 dev mock 说明性出现

    for path in FRONTEND_FILES:
        text = _read(path)
        if path.name == "style.css":
            continue
        for match in port_literal.finditer(text):
            raise AssertionError(
                f"{path.relative_to(ROOT)} 里写死了端口 {match.group(0)}；"
                "端口必须来自 GET /api/config，不能硬编码"
            )
        if path in (APP_JS, API_JS):
            for match in absolute.finditer(text):
                raise AssertionError(
                    f"{path.relative_to(ROOT)} 里出现绝对 URL {match.group(0)!r}；"
                    "FNOS 反代可能改 Host/前缀，必须用相对路径"
                )


def test_dom_ids_used_by_app_exist_in_index() -> None:
    index = _read(INDEX)
    declared = set(re.findall(r'id="([^"]+)"', index))
    used = set(re.findall(r'\$\("([^"]+)"\)', _read(APP_JS)))
    used |= set(re.findall(r'getElementById\("([^"]+)"\)', _read(APP_JS)))
    missing = sorted(used - declared)
    assert not missing, f"app.js 取了 index.html 里不存在的元素 id：{missing}"


def _strip_html_comments(text: str) -> str:
    return re.sub(r"<!--.*?-->", "", text, flags=re.S)


def test_no_client_side_secret_storage() -> None:
    forbidden = ("localStorage", "sessionStorage", "document.cookie")
    for path in (APP_JS, API_JS, PANEL / "login.html", FIRST_RUN):
        text = _strip_html_comments(_read(path))
        for token in forbidden:
            assert token not in text, (
                f"{path.relative_to(ROOT)} 里出现 {token}；面板不得在浏览器侧存会话或密码"
            )


def test_no_innerhtml_with_data() -> None:
    text = _read(APP_JS)
    assert "innerHTML" not in text, "app.js 不要用 innerHTML 拼数据，用 textContent/DOM API"


def test_first_run_password_template_is_a_placeholder() -> None:
    text = _read(FIRST_RUN)
    assert "__INITIAL_PASSWORD_PLACEHOLDER__" in text, "首启页缺少一次性初始密码模板占位"
    # 占位符只能是被服务端替换的标记，不能是看起来像真实密码的字符串
    marker = re.search(r'id="pw">([^<]+)<', text)
    assert marker, "首启页缺少密码展示节点"
    value = marker.group(1)
    assert value == "__INITIAL_PASSWORD_PLACEHOLDER__", f"首启页密码位不是模板占位：{value!r}"


def test_login_page_posts_to_relative_endpoint() -> None:
    text = _read(PANEL / "login.html")
    assert '"/api/auth/login"' in text, "登录页应调用相对路径 /api/auth/login"
    assert "location.replace" in text, "登录成功后应跳转到面板首页"
