"""应用装配：面板先起、驱动后起；驱动失败不能让面板打不开。

启动顺序是硬要求（阶段 3）：

1. 建数据目录、收紧 secret、生成确认码 → 面板上下文可用；
2. 再尝试启动驱动；失败只记录原因（`capture_unusable` / `not_ready` / 异常类名），
   面板照常监听，并在 `/api/live` 与 `/api/selfcheck` 里如实显示原因；
3. 驱动成功后，帧与两层会话状态注入面板上下文，`/api/live` 才有帧。

驱动与浏览器通过工厂注入，CI 里用假实现验证装配逻辑（没有真实 Chromium）。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from naruto_fnos.driver.chromium import ChromiumDriver, DriverNotReady
from naruto_fnos.driver.frame import STATUS_NOT_READY, FrameStore
from naruto_fnos.panel.server import PanelContext, build_context
from naruto_fnos.session.layers import SessionManager

DRIVER_OK = "ok"
DRIVER_FAILED = "failed"
TARGET_START = "https://start.qq.com/"

DriverFactory = Callable[[], ChromiumDriver]


@dataclass
class AppContext:
    """装配结果：面板上下文 + 驱动状态（驱动可以为 None）。"""

    panel: PanelContext
    session: SessionManager = field(default_factory=SessionManager)
    frames: FrameStore = field(default_factory=FrameStore)
    driver: ChromiumDriver | None = None
    driver_status: str = STATUS_NOT_READY
    driver_reason: str | None = None


def build_app(
    data_dir: Path,
    app_dest: Path,
    *,
    driver_factory: DriverFactory | None = None,
    target: str = TARGET_START,
    version: str | None = None,
) -> AppContext:
    """先装配面板（永不因驱动失败而失败），再尽力启动驱动。"""
    panel = build_context(data_dir, app_dest, version=version)
    app = AppContext(panel=panel)

    if driver_factory is None:
        app.driver_status = STATUS_NOT_READY
        app.driver_reason = "driver_not_configured"
        _attach(panel, app)
        return app

    try:
        driver = driver_factory()
    except Exception as exc:  # noqa: BLE001 - 装配失败要能被面板看见，不能让面板起不来
        app.driver_status = STATUS_NOT_READY
        app.driver_reason = f"factory_failed: {type(exc).__name__}: {exc}"
        _attach(panel, app)
        return app

    app.driver = driver
    app.frames = driver.store
    try:
        driver.launch(target)
        app.driver_status = DRIVER_OK
        app.driver_reason = None
    except (DriverNotReady, OSError, RuntimeError) as exc:
        app.driver_status = STATUS_NOT_READY
        app.driver_reason = f"launch_failed: {type(exc).__name__}: {exc}"
    _attach(panel, app)
    return app


def _attach(panel: PanelContext, app: AppContext) -> None:
    """把会话/帧/驱动状态挂到面板上下文（面板据此出接口）。"""
    panel.session = app.session
    panel.frames = app.frames
    panel.driver_status = app.driver_status
    panel.driver_reason = app.driver_reason


def capture_once(app: AppContext) -> str:
    """采一帧（驱动可用时）；返回状态字符串，供定时任务调用。"""
    if app.driver is None:
        app.driver_status = STATUS_NOT_READY
        app.driver_reason = "driver_not_started"
        return app.driver_status
    try:
        app.driver.capture()
    except Exception as exc:  # noqa: BLE001 - 采集失败转状态，不静默重试
        app.driver_status = app.driver.store.status()[0]
        app.driver_reason = str(exc)
        app.frames = app.driver.store
        return app.driver_status
    app.driver_status = app.driver.store.status()[0]
    app.driver_reason = app.driver.store.status()[1]
    app.frames = app.driver.store
    return app.driver_status
