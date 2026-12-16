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


def _strip_comments(text: str) -> str:
    """去掉 HTML 与 JS 注释：注释里解释"不允许 localStorage"不算违规。"""
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"(?m)^\s*//.*$", "", text)
    return text


def test_no_client_side_secret_storage() -> None:
    forbidden = ("localStorage", "sessionStorage", "document.cookie")
    for path in (APP_JS, API_JS, PANEL / "login.html", FIRST_RUN):
        text = _strip_comments(_read(path))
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
    assert '"api/auth/login"' in text or "'api/auth/login'" in text, (
        "登录页应调用相对路径 api/auth/login（反代带前缀时才能解析对）"
    )
    assert "location.replace" in text, "登录成功后应跳转到面板首页"


def test_auth_notice_is_present_and_not_dismissible() -> None:
    """免密默认下必须常驻风险提示，且不给关闭按钮。"""
    index = _read(INDEX)
    app = _read(APP_JS)
    assert 'id="auth-notice"' in index, "概览页缺少免密常驻提示条"
    assert "auth-notice-text" in index and "auth-notice-text" in app, "提示条缺少文案节点或未渲染"
    assert "任何能打开该入口的人都能操作本应用" in app, "缺少免密风险文案"
    notice = re.search(r'<div class="auth-notice".*?</div>', index, re.S)
    assert notice, "找不到提示条节点"
    assert 'aria-label="关闭' not in notice.group(0), "免密提示不允许做成可关闭的一次性弹窗"


def test_port_section_supports_read_only_mode() -> None:
    """port_editable 两态都要有：可写输入框 / 只读指引。"""
    index = _read(INDEX)
    app = _read(APP_JS)
    for element in ("port-editable", "port-readonly", "port-input", "port-readonly-value"):
        assert f'id="{element}"' in index, f"缺少端口区块元素 {element}"
    assert "port_editable" in app, "前端必须按服务端 port_editable 决定可写性"
    assert "port_read_only" in app, "缺少只读模式（403 port_read_only）的处理"
    assert "FNOS 应用中心" in index and "配置 → 端口" in index, "只读模式缺少改端口的指引"


def test_api_uses_base_path_from_config() -> None:
    api_js = _read(API_JS)
    app = _read(APP_JS)
    assert "export function setApiBase" in api_js, "api.js 应提供 setApiBase(base_path)"
    assert "base_path" in app, "前端应在拿到 config 后用 base_path 设置前缀"
    assert "/api/" not in api_js.replace("`${prefix}/api/`", ""), "api.js 不应把 /api/ 写死在多处"


def test_qr_refresh_is_not_triggered_by_client_timer() -> None:
    """契约：未扫码过期由服务端定时器换码；前端不得在定时器/轮询里发换码请求。

    否则多标签页/定时器会把用户正在确认的码换掉（scan_pending 的语义就是防这个）。
    0.1.5 简化后 refreshQr 只允许出现在「获取二维码」按钮的 requestQr 里。
    """
    app = _read(APP_JS)
    start = app.index("async function requestQr(")
    end = app.index("async function handleQrError(")
    body = app[start:end]
    assert "api.refreshQr" in body, "获取二维码按钮应通过 requestQr 调用 refreshQr"
    rest = app[:start] + app[end:]
    assert "refreshQr" not in rest, (
        "refreshQr 只能在 requestQr（按钮）里调用，定时器/轮询不得发换码请求"
    )


def test_non_get_requests_carry_csrf_header() -> None:
    """架构师定稿：所有非 GET 必须带 X-Naruto-Request: 1，否则服务端 403。"""
    api_js = _read(API_JS)
    assert "X-Naruto-Request" in api_js, "api.js 缺少 X-Naruto-Request 头"
    assert 'if (method !== "GET")' in api_js, (
        "应在统一 request() 里给所有非 GET 加头，避免逐个接口漏加"
    )
    # 前端不应绕过 api 客户端直接 fetch 写接口
    app = _read(APP_JS)
    assert "fetch(" not in app, "app.js 不应直接 fetch；写操作必须走 api.js（统一加 CSRF 头）"


def test_auth_mode_uses_final_endpoint() -> None:
    api_js = _read(API_JS)
    assert '"/auth/mode"' in api_js, "认证模式切换应走定稿路径 POST /api/auth/mode"
    assert '"/config/auth"' not in api_js, "不应再使用旧的 /api/config/auth"


def test_admin_confirm_dialog_exists() -> None:
    index = _read(INDEX)
    app = _read(APP_JS)
    for element in ("confirm-dialog", "confirm-code", "confirm-ok", "confirm-cancel"):
        assert f'id="{element}"' in index, f"缺少管理确认码对话框元素 {element}"
    assert "askAdminConfirm" in app, "缺少确认码交互实现"
    assert "confirm_code" in app and "confirm_code" in _read(API_JS), (
        "确认码字段名应为 confirm_code"
    )
    assert "admin_confirm.txt" in index or "admin_confirm.txt" in app, "应给出确认码获取路径提示"
    # 加严/降级方向性判定必须在
    assert "AUTH_RANK" in app, "缺少认证模式方向性判定（加严要确认码、降级要已认证）"


def test_no_blocking_window_prompt_for_admin_actions() -> None:
    app = _read(APP_JS)
    assert "window.prompt(" not in app, "管理动作不要用 window.prompt，改用确认码对话框"


def test_qr_image_uses_api_with_not_ready_placeholder() -> None:
    app = _read(APP_JS)
    api_js = _read(API_JS)
    assert "qrImage" in api_js and '"/qr/image"' in api_js, "二维码出图应走 GET /api/qr/image"
    assert "not_ready" in app, "409 not_ready 时应显示占位而不是报错"


def test_qr_area_simplified_to_show_or_hint() -> None:
    """QR 区按参考仓机制退化：有图即显示、无图即提示（0.1.5 简化）。

    对偶：把「换一张 / 立即失效」按钮、倒计时徽标或状态徽标加回来必红。
    """
    app = _read(APP_JS)
    index = _read(INDEX)
    # 简化后必须存在的：获取二维码按钮 + 无图提示 + not_ready 占位文案
    assert 'id="btn-qr-get"' in index, "应保留「获取二维码」按钮"
    assert "btn-qr-get" in app and 'addEventListener("click", requestQr)' in app, (
        "获取二维码按钮应绑定 requestQr"
    )
    assert "登录服务未装配（阶段 5），暂无法出码" in app, (
        "not_ready 占位应如实说明未装配，不误导为操作失败"
    )
    # 简化后必须不存在：换一张/立即失效按钮、倒计时徽标、状态徽标及其逻辑
    for gone in ("btn-qr-refresh", "btn-qr-release", "qr-countdown", "qr-badge"):
        assert f'id="{gone}"' not in index, f"QR 区已简化，不应再出现 {gone}"
    for gone in ("requestRefresh", "updateCountdown", "QR_STATES"):
        assert gone not in app, f"QR 区已简化，不应再出现 {gone} 逻辑"
