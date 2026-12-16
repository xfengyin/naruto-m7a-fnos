"""START 登录页驱动与二维码生产者（0.1.5）。

机制（照参考仓「引擎自起浏览器 + 面板读图」，自有实现）：
- 需要扫码时，应用驱动自己拉起的 Chromium 进 START 登录弹层，
  找到 graph.qq.com 授权 iframe 的可见区域，局部截图即二维码 PNG；
- 二维码经 `QrTracker.set_image()` **只存内存**，不落盘、不写日志（取证红线）；
- 扫码人工完成；本模块**不自动登录、不点击登录确认**，只观察登录态。
"""

from __future__ import annotations

from naruto_fnos.driver.chromium import CdpTransport, ChromiumDriver
from naruto_fnos.panel.qr import STATE_PENDING_SCAN, STATE_WAITING_SCAN, QrTracker

# 与 spike qrrefresh_probe 验证过的路径一致：登录按钮 → graph.qq.com iframe。
LOGIN_BUTTON_JS = r"""
(() => {
  function vis(el){ if(!el) return false; const s=getComputedStyle(el), r=el.getBoundingClientRect();
    return s.display!=='none' && s.visibility!=='hidden' && r.width>0 && r.height>0; }
  const sel = ['#start-login-box .login-btn','.login-btn','button.login-btn','#login-btn','a.login-btn'];
  for (const q of sel) { const el = document.querySelector(q);
    if (el && vis(el)) { const r = el.getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; } }
  const all = Array.from(document.querySelectorAll('button,a,div[role=button]'))
    .filter(e => vis(e) && /登录|扫码/.test((e.innerText||'').trim()) && (e.innerText||'').trim().length<20);
  if (all.length) { const r = all[0].getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; }
  return null;
})()
"""

# 找 graph.qq.com 授权 iframe 的可见区域（登录二维码就在其中）。
QR_IFRAME_JS = r"""
(() => {
  function vis(el){ if(!el) return false; const s=getComputedStyle(el), r=el.getBoundingClientRect();
    return s.display!=='none' && s.visibility!=='hidden' && r.width>0 && r.height>0; }
  const frames = Array.from(document.querySelectorAll('iframe')).filter(vis);
  for (const f of frames) {
    try { const host = new URL(f.src).hostname; if (host.includes('graph.qq.com') || host.includes('xui.ptlogin2.qq.com')) {
      const r = f.getBoundingClientRect(); return [Math.floor(r.x), Math.floor(r.y), Math.ceil(r.width), Math.ceil(r.height)]; } }
    catch { /* 跨域 src 读不到就跳过 */ }
  }
  return null;
})()
"""

LOGIN_OK_JS = r"""
(() => {
  // 登录态已建立：登录按钮消失、用户昵称/头像出现（只判存在性，不读账号内容）。
  const loginBtn = document.querySelector('#start-login-box .login-btn, .login-btn');
  if (loginBtn) { const s=getComputedStyle(loginBtn); const r=loginBtn.getBoundingClientRect();
    if (s.display!=='none' && r.width>0) return false; }
  const nick = document.querySelector('.user-nick, .nick-name, [class*=user][class*=name]');
  return !!nick;
})()
"""


class StartPage:
    """驱动 START 页面：开登录弹层、取二维码 PNG、判登录态（全部经 CDP evaluate/截图）。"""

    def __init__(self, transport: CdpTransport) -> None:
        self._transport = transport

    def login_button_rect(self) -> list[int] | None:
        value = self._transport.evaluate(LOGIN_BUTTON_JS)
        if isinstance(value, list) and len(value) == 4:
            return [int(v) for v in value]
        return None

    def qr_iframe_rect(self) -> list[int] | None:
        value = self._transport.evaluate(QR_IFRAME_JS)
        if isinstance(value, list) and len(value) == 4:
            return [int(v) for v in value]
        return None

    def open_login_dialog(self) -> bool:
        rect = self.login_button_rect()
        if not rect:
            return False
        x, y, w, h = rect
        self._transport.click(x + w // 2, y + h // 2)
        return True

    def qr_png(self) -> bytes | None:
        rect = self.qr_iframe_rect()
        if not rect:
            return None
        x, y, w, h = rect
        if w <= 0 or h <= 0 or w > 4000 or h > 4000:
            return None
        return self._transport.capture_clip(x, y, w, h)

    def login_ok(self) -> bool:
        return bool(self._transport.evaluate(LOGIN_OK_JS))


class StartLoginManager:
    """扫码状态机 ↔ 真实二维码的接线器：由心跳/换码请求驱动，只维护码，不代登录。"""

    def __init__(self, driver: ChromiumDriver, qr: QrTracker, target_url: str) -> None:
        self.driver = driver
        self.qr = qr
        self.target_url = target_url
        self._last_nav: float = 0.0

    def _page(self) -> StartPage:
        return StartPage(self.driver.transport)

    def sync(self, start_state: str) -> bool:
        """按 START 层状态维护二维码；返回 True 表示当前有一枚可展示的真码。

        - 需要扫码（unknown/expired/signed_out）且当前无可用码 → 打开登录弹层并注入真码；
        - 已扫码待确认 → 查登录是否成功，成功则作废当前码（登录态由探测自然转 ready）；
        - 已 ready → 不产码（已有会话）。
        """
        state = self.qr.snapshot().state
        if start_state == "ready":
            if state in (STATE_PENDING_SCAN, STATE_WAITING_SCAN):
                self.qr.consume()
            return False
        if state == STATE_WAITING_SCAN:
            try:
                if self._page().login_ok():
                    self.qr.consume()
                    return False
            except Exception:  # noqa: BLE001 - 观察失败不影响下一轮心跳
                pass
            return True  # 已扫码，等确认期间保留这枚码
        if state == STATE_PENDING_SCAN:
            return True
        # 无可用码 → 尝试产码
        try:
            self._ensure_qr()
        except Exception:  # noqa: BLE001 - 产码失败保持无码态，等下一次触发
            return False
        return self.qr.snapshot().state == STATE_PENDING_SCAN

    def _ensure_qr(self) -> None:
        page = self._page()
        if page.login_button_rect() is None:
            self.driver.transport.navigate(self.target_url)
        if not page.open_login_dialog():
            return
        png = page.qr_png()
        if not png:
            return
        # 先置状态再注图：QrTracker.start() 会清空旧图（保证不残留上一枚码）。
        self.qr.start()
        self.qr.set_image(png)
