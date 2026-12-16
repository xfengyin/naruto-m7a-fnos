"""面板认证：一次性初始密码、PBKDF2 校验、内存会话（从 spike 迁移）。

安全约定（团队红线，均已在 S13a 验证过）：

- 初始密码只在第一次打开面板时展示一次，落盘 0600，之后只能改密；
- 已存在的 `auth.json` / `initial_password.txt` 在启动时收紧为 0600，**不读内容**；
- 会话只存在内存里，cookie 名 `naruto_session`，idle 12 小时过期；
- 改密后清空所有会话（旧 cookie 立即失效）；
- 日志只记事件与来源 IP，绝不记密码、哈希、cookie 值。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any

COOKIE_NAME = "naruto_session"
SESSION_IDLE_SECONDS = 12 * 3600
PBKDF2_ITERATIONS = 200_000

AUTH_FILENAME = "auth.json"
INITIAL_PW_FILENAME = "initial_password.txt"

NONCE_BYTES = 16
TOKEN_BYTES = 32


def now_iso() -> str:
    """带时区的秒级 ISO 时间。"""
    from datetime import datetime

    return datetime.now().astimezone().isoformat(timespec="seconds")


def auth_path(data_dir: Path) -> Path:
    """auth.json 路径。"""
    return Path(data_dir) / AUTH_FILENAME


def initial_password_path(data_dir: Path) -> Path:
    """初始密码文件路径。"""
    return Path(data_dir) / INITIAL_PW_FILENAME


def read_json(path: Path, default: Any) -> Any:
    """读 JSON；缺失或坏掉返回默认值。"""
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def atomic_write_text(path: Path, text: str, mode: int = 0o600) -> None:
    """原子写文本并固定权限。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def atomic_write_json(path: Path, payload: object, mode: int = 0o600) -> None:
    """原子写 JSON 并固定权限。"""
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=1) + "\n", mode)


def harden_secret_files(data_dir: Path) -> list[str]:
    """把已存在的 secret 文件收紧为 0600，返回被收紧的文件名（不读内容）。"""
    hardened: list[str] = []
    for name in (INITIAL_PW_FILENAME, AUTH_FILENAME):
        path = Path(data_dir) / name
        if not path.is_file():
            continue
        try:
            if (path.stat().st_mode & 0o777) == 0o600:
                continue
            os.chmod(path, 0o600)
            hardened.append(name)
        except OSError:
            continue
    return hardened


def hash_password(password: str, salt: bytes, iterations: int) -> str:
    """PBKDF2-SHA256 十六进制摘要。"""
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations).hex()


def verify_password(data_dir: Path, password: str) -> bool:
    """校验密码；auth.json 缺失或损坏一律 False。"""
    record = read_json(auth_path(data_dir), None)
    if not isinstance(record, dict):
        return False
    try:
        salt = bytes.fromhex(str(record.get("salt", "")))
        iterations = int(record.get("iterations", PBKDF2_ITERATIONS))
        expected = str(record.get("hash", ""))
    except (TypeError, ValueError):
        return False
    if not salt or not expected:
        return False
    return hmac.compare_digest(hash_password(password, salt, iterations), expected)


def ensure_auth(data_dir: Path) -> bool:
    """首次启动生成初始密码；返回是否新建。

    已有 auth.json 时只收紧权限，绝不改写内容（0.0.5 修复的缺陷点）。
    """
    data_dir = Path(data_dir)
    harden_secret_files(data_dir)
    if auth_path(data_dir).exists():
        return False

    password = "naruto-" + secrets.token_hex(8)
    salt = secrets.token_bytes(NONCE_BYTES)
    record = {
        "algorithm": "pbkdf2_sha256",
        "iterations": PBKDF2_ITERATIONS,
        "salt": salt.hex(),
        "hash": hash_password(password, salt, PBKDF2_ITERATIONS),
        "created_at": now_iso(),
        "initial_shown": False,
    }
    atomic_write_text(initial_password_path(data_dir), password + "\n", 0o600)
    atomic_write_json(auth_path(data_dir), record, 0o600)
    return True


def password_changed(data_dir: Path) -> bool:
    """用户是否已改过初始密码（改密后会删掉初始密码文件）。"""
    record = read_json(auth_path(data_dir), None)
    if not isinstance(record, dict):
        return False
    return bool(record.get("password_changed_at"))


def set_password(data_dir: Path, new_password: str) -> None:
    """改密：重写 salt/hash，删除初始密码文件，标记已改密。"""
    data_dir = Path(data_dir)
    record = read_json(auth_path(data_dir), None)
    if not isinstance(record, dict):
        record = {"algorithm": "pbkdf2_sha256", "initial_shown": True}
    salt = secrets.token_bytes(NONCE_BYTES)
    record["algorithm"] = "pbkdf2_sha256"
    record["salt"] = salt.hex()
    record["iterations"] = PBKDF2_ITERATIONS
    record["hash"] = hash_password(new_password, salt, PBKDF2_ITERATIONS)
    record["password_changed_at"] = now_iso()
    record["initial_shown"] = True
    atomic_write_json(auth_path(data_dir), record, 0o600)
    try:
        initial_password_path(data_dir).unlink()
    except OSError:
        pass


def initial_password_pending(data_dir: Path) -> bool:
    """是否还有未展示过的一次性初始密码。"""
    record = read_json(auth_path(data_dir), None)
    if not isinstance(record, dict) or record.get("initial_shown"):
        return False
    return initial_password_path(data_dir).is_file()


def consume_initial_password(data_dir: Path) -> str | None:
    """取出并标记已展示（只取一次）；失败返回 None。"""
    data_dir = Path(data_dir)
    record = read_json(auth_path(data_dir), None)
    if not isinstance(record, dict) or record.get("initial_shown"):
        return None
    path = initial_password_path(data_dir)
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not value:
        return None
    record["initial_shown"] = True
    atomic_write_json(auth_path(data_dir), record, 0o600)
    return value


class SessionStore:
    """内存会话表：token → 时间戳；进程重启即全部失效。"""

    def __init__(self, idle_seconds: int = SESSION_IDLE_SECONDS) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, dict[str, float]] = {}
        self._idle = idle_seconds

    def create(self) -> str:
        """新建会话，返回 token（只回给 cookie，不写日志）。"""
        token = secrets.token_urlsafe(TOKEN_BYTES)
        current = time.time()
        with self._lock:
            self._sessions[token] = {"created": current, "seen": current}
        return token

    def touch(self, token: str | None) -> bool:
        """校验并续期；过期或不存在返回 False。"""
        if not token:
            return False
        current = time.time()
        with self._lock:
            session = self._sessions.get(token)
            if session is None:
                return False
            if current - float(session.get("seen", 0)) > self._idle:
                self._sessions.pop(token, None)
                return False
            session["seen"] = current
            return True

    def drop(self, token: str | None) -> None:
        """注销单个会话。"""
        if not token:
            return
        with self._lock:
            self._sessions.pop(token, None)

    def clear(self) -> None:
        """清空全部会话（改密后调用）。"""
        with self._lock:
            self._sessions.clear()

    def count(self) -> int:
        """当前活动会话数（自检用）。"""
        with self._lock:
            return len(self._sessions)
