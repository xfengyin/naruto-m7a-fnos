"""驱动层测试：启动参数白名单、整帧节流、采集失败状态、几何如实上报。"""

from __future__ import annotations

from datetime import datetime

import pytest

from naruto_fnos.driver import flags
from naruto_fnos.driver.chromium import CaptureUnusable, ChromiumDriver, DriverNotReady
from naruto_fnos.driver.frame import (
    STATUS_CAPTURE_UNUSABLE,
    STATUS_OK,
    FrameStore,
)

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16


def test_verified_flags_are_eight_and_clean() -> None:
    assert len(flags.VERIFIED_FLAGS) == 8
    for flag in flags.VERIFIED_FLAGS:
        assert not any(bad in flag.lower() for bad in flags.FORBIDDEN_SUBSTRINGS)


@pytest.mark.parametrize(
    "bad",
    [
        "--disable-blink-features=AutomationControlled",
        "--disable-blink-features=automationcontrolled",
        "--excludeSwitches=enable-automation",
        "--enable-automation",
        "--user-agent=Mozilla/5.0 stealth",
    ],
)
def test_build_flags_rejects_bypass_args(bad: str) -> None:
    with pytest.raises(flags.ForbiddenFlagError):
        flags.build_flags([bad])


def test_build_flags_rejects_unknown_flag() -> None:
    with pytest.raises(flags.ForbiddenFlagError):
        flags.build_flags(["--load-extension=/tmp/evil"])


def test_build_flags_allows_window_size_override() -> None:
    argv = flags.build_flags(["--window-size=1280,520"])
    assert "--window-size=1280,520" in argv


def test_assert_no_bypass_scans_argv() -> None:
    flags.assert_no_bypass(flags.VERIFIED_FLAGS)
    with pytest.raises(flags.ForbiddenFlagError):
        flags.assert_no_bypass([*flags.VERIFIED_FLAGS, "--disable-web-security"])


def test_frame_store_throttles_to_one_fps() -> None:
    store = FrameStore(interval_seconds=1.0)
    now = datetime(2026, 12, 16, 12, 0, 0).astimezone()
    first = store.publish(PNG, (1280, 520), (0, 60, 1280, 460), 100.0, now)
    assert first is not None and first.seq == 1
    dropped = store.publish(PNG, (1280, 520), (0, 60, 1280, 460), 100.4, now)
    assert dropped is None, "1 fps 之外的帧必须丢弃，不排队"
    second = store.publish(PNG, (1280, 520), (0, 60, 1280, 460), 101.1, now)
    assert second is not None and second.seq == 2


def test_frame_headers_report_real_viewport() -> None:
    store = FrameStore()
    now = datetime(2026, 12, 16, 12, 0, 0).astimezone()
    frame = store.publish(PNG, (1280, 520), (0, 60, 1280, 460), 1.0, now)
    assert frame is not None
    headers = frame.headers()
    assert headers["X-Viewport"] == "1280x520", "窗口实际是 520 就不能报 720"
    assert headers["X-Frame-Rect"] == "0,60,1280,460"
    assert headers["X-Frame-Id"] == "1"
    assert headers["X-Frame-Ts"].startswith("2026-12-16T12:00:00")


class FakeLauncher:
    def __init__(self) -> None:
        self.argv: list[str] = []
        self.stopped = False

    def start(self, argv: list[str]) -> None:
        self.argv = argv

    def stop(self) -> None:
        self.stopped = True


class FakeTransport:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.clicks: list[tuple[int, int]] = []
        self.navigated: list[str] = []
        self.eval_values: list[object] = []
        self._eval_script: str | None = None

    def capture(self) -> tuple[bytes, tuple[int, int], tuple[int, int, int, int]]:
        if self.fail:
            raise RuntimeError("renderer crashed")
        return PNG, (1280, 520), (0, 60, 1280, 460)

    def capture_clip(self, x: int, y: int, width: int, height: int) -> bytes:
        return PNG

    def click(self, x: int, y: int) -> None:
        self.clicks.append((x, y))

    def navigate(self, url: str) -> None:
        self.navigated.append(url)

    def evaluate(self, expression: str) -> object:
        self._eval_script = expression
        if self.eval_values:
            return self.eval_values.pop(0)
        return None


def test_driver_launch_uses_whitelisted_flags() -> None:
    launcher = FakeLauncher()
    driver = ChromiumDriver(launcher=launcher, transport=FakeTransport())
    driver.launch("start.qq.com")
    assert launcher.argv == list(flags.VERIFIED_FLAGS)


def test_capture_failure_marks_unusable_without_retry() -> None:
    store = FrameStore()
    driver = ChromiumDriver(
        launcher=FakeLauncher(), transport=FakeTransport(fail=True), store=store
    )
    driver.launch("start.qq.com")
    with pytest.raises(CaptureUnusable):
        driver.capture()
    assert store.status()[0] == STATUS_CAPTURE_UNUSABLE
    assert store.latest() is None, "失败不产生帧，也不静默补一帧"


def test_capture_frame_requires_frame() -> None:
    driver = ChromiumDriver(launcher=FakeLauncher(), transport=FakeTransport())
    with pytest.raises(DriverNotReady):
        driver.capture_frame()
    driver.launch("start.qq.com")
    driver.capture()
    assert driver.capture_frame().startswith(b"\x89PNG")
    assert driver.observe()["viewport"] == "1280x520"


def test_click_rejects_out_of_viewport() -> None:
    driver = ChromiumDriver(launcher=FakeLauncher(), transport=FakeTransport())
    driver.launch("start.qq.com")
    driver.capture()
    with pytest.raises(ValueError):
        driver.click(2000, 10)
    driver.click(10, 10)


def test_store_status_after_success_is_ok() -> None:
    store = FrameStore()
    driver = ChromiumDriver(launcher=FakeLauncher(), transport=FakeTransport(), store=store)
    driver.launch("start.qq.com")
    driver.capture()
    assert store.status()[0] == STATUS_OK
