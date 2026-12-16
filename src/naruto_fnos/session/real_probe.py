"""真实会话探测（0.1.5）：接应用自起浏览器，START 层判登录态；游戏层留阶段 5 真机。

只判态、不点击、不自动登录（红线不变）。探测失败由 SessionProbe 落成
blocked(state_ambiguous)，不重试。
"""

from __future__ import annotations

from typing import Any

from naruto_fnos.session.layers import (
    REASON_STATE_AMBIGUOUS,
    LayerStatus,
    blocked,
    ready,
    unknown,
)
from naruto_fnos.session.probe import SessionProbe

# START 页登录态判定：登录按钮消失且用户昵称出现（只判存在性，不读账号内容）。
START_LOGIN_OK_JS = r"""
(() => {
  function vis(el){ if(!el) return false; const s=getComputedStyle(el), r=el.getBoundingClientRect();
    return s.display!=='none' && s.visibility!=='hidden' && r.width>0 && r.height>0; }
  const loginBtn = document.querySelector('#start-login-box .login-btn, .login-btn');
  if (loginBtn && vis(loginBtn)) return false;
  const nick = document.querySelector('.user-nick, .nick-name, [class*=user][class*=name]');
  return !!nick;
})()
"""


def make_start_probe(driver: Any) -> SessionProbe:
    """构造真实两层探测；游戏层当前如实返回 unknown（窗口切换属阶段 5 实机）。"""

    def check_start() -> LayerStatus:
        transport = getattr(driver, "transport", None)
        if transport is None:
            return unknown()
        try:
            ok = bool(transport.evaluate(START_LOGIN_OK_JS))
        except Exception:  # noqa: BLE001 - 探测失败只落状态
            return blocked(REASON_STATE_AMBIGUOUS)
        if ok:
            from datetime import datetime

            now = datetime.now().astimezone().isoformat(timespec="seconds")
            return ready(now=now)
        return unknown()

    def check_game() -> LayerStatus:
        # 游戏层需要新窗口（Target 切换）与 video 判定，属阶段 5 实机项；接线但如实 unknown。
        return unknown()

    return SessionProbe(check_start=check_start, check_game=check_game)
