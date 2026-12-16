"""包骨架测试：导出、子包可导入、驱动契约形状。"""

import importlib

import pytest

import naruto_fnos
from naruto_fnos.driver import DeviceDriver

SUBPACKAGES = ["driver", "session", "scheduler", "shell", "task"]


def test_version_is_declared() -> None:
    assert isinstance(naruto_fnos.__version__, str)
    assert naruto_fnos.__version__.count(".") >= 1


@pytest.mark.parametrize("name", SUBPACKAGES)
def test_subpackages_import(name: str) -> None:
    module = importlib.import_module(f"naruto_fnos.{name}")
    assert module is not None


def test_driver_protocol_exposes_four_actions() -> None:
    """驱动契约的四个动作是团队已定接口，骨架阶段就锁住，避免实现时改名。"""
    for action in ("launch", "capture_frame", "click", "observe"):
        assert hasattr(DeviceDriver, action), f"缺少驱动动作 {action}"


def test_driver_protocol_is_structural() -> None:
    """runtime_checkable：第三方实现只需结构匹配，不强制继承。"""

    class Fake:
        def __init__(self) -> None:
            self.target: str = ""
            self.clicks: list[tuple[int, int]] = []

        def launch(self, target: str) -> None:
            self.target = target

        def capture_frame(self) -> bytes:
            return b""

        def click(self, x: int, y: int) -> None:
            self.clicks.append((x, y))

        def observe(self) -> dict[str, str]:
            return {}

    assert isinstance(Fake(), DeviceDriver)


def test_driver_protocol_rejects_incomplete_impl() -> None:
    """负控：只有一半动作的实现必须不被认为是驱动，否则契约形同虚设。"""

    class Half:
        def __init__(self) -> None:
            self.target: str = ""

        def launch(self, target: str) -> None:
            self.target = target

    assert not isinstance(Half(), DeviceDriver)
