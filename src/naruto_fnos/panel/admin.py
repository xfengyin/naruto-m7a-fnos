"""管理确认码：免密模式下「加严类」动作的一次性再确认。

用户要求取消面板登录密码，但改端口、开启 LAN、把认证从 `off` 提级这类动作
不应被任何能打开面板的人随手点掉，因此用一枚**本机文件里的确认码**做再确认：

- 16 字节随机量的十六进制（32 字符）写入 `$TRIM_PKGVAR/admin_confirm.txt`，权限 0600；
- 只做常量时间比较，不读日志、不回显、不出现在任何证据里；
- 连续 5 次失败锁 60 秒（进程内计数，重启即清零）；
- 本机直连可免确认码（`guards.is_local_direct`），远端必须带码。
"""

from __future__ import annotations

import hmac
import os
import secrets
import threading
import time
from collections.abc import Callable
from pathlib import Path

CONFIRM_FILENAME = "admin_confirm.txt"
CONFIRM_BYTES = 16
MAX_FAILURES = 5
LOCK_SECONDS = 60

E_CONFIRM_REQUIRED = "admin_confirm_required"
E_CONFIRM_INVALID = "confirm_code_invalid"
E_CONFIRM_LOCKED = "admin_confirm_locked"


def confirm_path(data_dir: Path) -> Path:
    """确认码文件路径。"""
    return Path(data_dir) / CONFIRM_FILENAME


def ensure_confirm_code(data_dir: Path) -> bool:
    """首次启动生成确认码；已存在则只收紧权限，不改写内容。返回是否新建。"""
    data_dir = Path(data_dir)
    path = confirm_path(data_dir)
    if path.exists():
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    code = secrets.token_hex(CONFIRM_BYTES)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(code + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return True


def verify_confirm_code(data_dir: Path, supplied: str | None) -> bool:
    """常量时间比较确认码；文件缺失或内容异常一律 False。"""
    if not supplied:
        return False
    try:
        expected = confirm_path(data_dir).read_text(encoding="utf-8").strip()
    except OSError:
        return False
    if not expected:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), supplied.strip().encode("utf-8"))


class ConfirmLimiter:
    """失败计数与锁定（按数据目录维度，进程内）。"""

    def __init__(
        self,
        *,
        max_failures: int = MAX_FAILURES,
        lock_seconds: float = LOCK_SECONDS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._failures = 0
        self._locked_until = 0.0
        self._max = max_failures
        self._lock_seconds = lock_seconds
        self._clock = clock or time.time

    def locked(self) -> bool:
        """当前是否仍在锁定期。"""
        with self._lock:
            return self._clock() < self._locked_until

    def retry_after(self) -> int:
        """锁定期剩余秒数（未锁定为 0）。"""
        with self._lock:
            remaining = self._locked_until - self._clock()
            return max(0, int(remaining + 0.999))

    def record_failure(self) -> None:
        """记一次失败；达到阈值后进入锁定期并清零计数。"""
        with self._lock:
            self._failures += 1
            if self._failures >= self._max:
                self._locked_until = self._clock() + self._lock_seconds
                self._failures = 0

    def record_success(self) -> None:
        """成功即清空失败计数。"""
        with self._lock:
            self._failures = 0
            self._locked_until = 0.0
