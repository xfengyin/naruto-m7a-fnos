"""应用装配：面板先起、驱动后起；驱动失败不能让面板打不开。

启动顺序是硬要求（阶段 3）：

1. 建数据目录、收紧 secret、生成确认码 → 面板上下文可用；
2. 再尝试启动驱动；失败只记录原因（`driver_not_configured` / `factory_failed` /
   `launch_failed`），面板照常监听，并在 `/api/live`、`/api/selfcheck` 里如实显示；
3. 无论驱动是否可用，都装配好锚点注册表 + 三任务 flow + 一轮执行器，
   这样 `/api/run` 的语义完整（驱动不可用时点击会报错，且锚点本就未验证）。

驱动与浏览器通过工厂注入，CI 里用假实现验证装配逻辑（没有真实 Chromium）。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from naruto_fnos.driver.chromium import ChromiumDriver, DriverNotReady
from naruto_fnos.driver.frame import STATUS_NOT_READY, FrameStore
from naruto_fnos.driver.start import StartLoginManager
from naruto_fnos.panel.server import PanelContext, build_context
from naruto_fnos.scheduler.executor import RoundExecutor
from naruto_fnos.session.layers import SessionManager
from naruto_fnos.session.probe import SessionProbe
from naruto_fnos.task.anchors import AnchorRegistry, ClickTarget
from naruto_fnos.task.flow import TaskFlow

DRIVER_OK = "ok"
TARGET_START = "https://start.qq.com/"

DriverFactory = Callable[[], ChromiumDriver]


class _NoDriver:
    """驱动不可用时的占位点击目标：一旦真被调用就报错，绝不静默成功。"""

    def click(self, x: int, y: int) -> None:
        raise DriverNotReady("驱动未启动，禁止点击")


@dataclass
class AppContext:
    """装配结果：面板上下文 + 驱动状态（驱动可以为 None）+ 执行器。"""

    panel: PanelContext
    session: SessionManager = field(default_factory=SessionManager)
    frames: FrameStore = field(default_factory=FrameStore)
    driver: ChromiumDriver | None = None
    driver_status: str = STATUS_NOT_READY
    driver_reason: str | None = None
    registry: AnchorRegistry = field(default_factory=AnchorRegistry.default)
    flow: TaskFlow | None = None
    executor: RoundExecutor | None = None
    session_probe: SessionProbe | None = None
    qr_manager: StartLoginManager | None = None


def build_app(
    data_dir: Path,
    app_dest: Path,
    *,
    driver_factory: DriverFactory | None = None,
    target: str = TARGET_START,
    version: str | None = None,
    probe_factory: Callable[[ChromiumDriver], SessionProbe] | None = None,
) -> AppContext:
    """先装配面板（永不因驱动失败而失败），再尽力启动驱动，最后装配执行器。

    `probe_factory` 在驱动可用后调用（真实实现接 CDP，CI 用假实现）；驱动可用时
    同时挂上扫码管理器（二维码只存内存，扫码人工完成）。
    """
    data = Path(data_dir)
    panel = build_context(data, app_dest, version=version)
    app = AppContext(panel=panel)

    if driver_factory is None:
        app.driver_status = STATUS_NOT_READY
        app.driver_reason = "driver_not_configured"
    else:
        try:
            driver = driver_factory()
        except Exception as exc:  # noqa: BLE001 - 装配失败要能被面板看见，不能让面板起不来
            driver = None
            app.driver_status = STATUS_NOT_READY
            app.driver_reason = f"factory_failed: {type(exc).__name__}: {exc}"
        if driver is not None:
            app.driver = driver
            app.frames = driver.store
            try:
                driver.launch(target)
                app.driver_status = DRIVER_OK
                app.driver_reason = None
            except (DriverNotReady, OSError, RuntimeError) as exc:
                app.driver_status = STATUS_NOT_READY
                app.driver_reason = f"launch_failed: {type(exc).__name__}: {exc}"

    clicker: ClickTarget
    if app.driver is not None:
        clicker = app.driver
    else:
        clicker = _NoDriver()
    flow = TaskFlow(
        driver=clicker,
        registry=app.registry,
        audit_path=data / "anchor-audit.log",
        state_path=data / "task_state.json",
    )
    app.flow = flow
    app.executor = RoundExecutor(session=app.session, flow=flow)
    # 任务开始时更新面板运行态（running + current_task），结束后清空。
    flow.progress = lambda task: _on_progress(panel, task)
    # 驱动可用时挂上会话探测与扫码管理器（两者都只判态/产码，不点击任务目标）。
    if app.driver is not None:
        if probe_factory is not None:
            app.session_probe = probe_factory(app.driver)
        app.qr_manager = StartLoginManager(driver=app.driver, qr=panel.qr, target_url=target)
    _attach(panel, app)
    return app


def _on_progress(panel: PanelContext, task: str | None) -> None:
    """把「当前执行到哪个任务」写进面板运行态（接口读它显示 running）。"""
    with panel.run_state_lock:
        panel.run_state["current_task"] = task


def _attach(panel: PanelContext, app: AppContext) -> None:
    """把会话/帧/驱动状态/执行器/探测/扫码管理器挂到面板上下文（面板据此出接口）。"""
    panel.session = app.session
    panel.frames = app.frames
    panel.driver = app.driver
    panel.driver_status = app.driver_status
    panel.driver_reason = app.driver_reason
    panel.round_executor = app.executor
    panel.run_audit_path = panel.data_dir / "run-audit.log"
    panel.session_probe = app.session_probe
    panel.qr_manager = app.qr_manager


def capture_once(app: AppContext) -> str:
    """采一帧（驱动可用时）；返回状态字符串，供心跳调用，绝不触发点击。"""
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
