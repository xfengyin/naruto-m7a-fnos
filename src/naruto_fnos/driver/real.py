"""真实 Chromium 启动与 CDP 传输（0.1.5：照参考仓「应用自起浏览器」机制，只借机制不抄代码）。

- 浏览器：内置/自动下载 Chrome for Testing（打包负责随包或首装下载），或系统 chromium；
  由应用自己拉起，用户零装配。启动参数仍走 `flags.build_flags()` 白名单，不掺任何绕过项。
- 传输：连 Chromium 的 `--remote-debugging-port`（HTTP `/json` + 最小 websocket 客户端），
  发 `Page.captureScreenshot`（整帧/局部 clip）与 `Runtime.evaluate`；纯标准库实现，无第三方依赖。
- 红线：不注入 navigator.webdriver 改写、不采集 cookie/localStorage、二维码不落盘。

CI 无真实浏览器：本模块真实实现只做真机验证（阶段 5）；接线与状态机由假实现单测覆盖。
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import shutil
import socket
import struct
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from naruto_fnos.driver import flags
from naruto_fnos.driver.chromium import ChromiumDriver

BROWSER_ENV = "NARUTO_BROWSER"
PROFILE_ENV = "NARUTO_PROFILE_DIR"
NO_SANDBOX_ENV = "NARUTO_NO_SANDBOX"
DEFAULT_TARGET = "https://start.qq.com/webgame/gamedetail/700724"


def resolve_browser() -> str | None:
    """返回可用的 Chromium 可执行文件（环境变量优先，其次内置/系统）。"""
    candidates = [
        os.environ.get(BROWSER_ENV),
        # 打包随包/首装下载的 Chrome for Testing 常见落点
        "/opt/naruto-fnos/chrome-linux64/chrome",
        "/vol1/@appdata/com.naruto.fnos/browser/chrome-linux64/chrome",
    ]
    for cand in candidates:
        if cand and Path(cand).is_file() and os.access(cand, os.X_OK):
            return cand
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class ChromeLauncher:
    """按白名单参数 + 固定 profile 拉起 Chromium，并记录调试端口。"""

    def __init__(self, browser: str, profile_dir: Path, port: int | None = None) -> None:
        self.browser = browser
        self.profile_dir = Path(profile_dir)
        self.port = port or _pick_free_port()
        self._process: subprocess.Popen[Any] | None = None

    def start(self, argv: list[str]) -> None:
        """argv 已含白名单参数；这里追加 profile、调试端口与可选 --no-sandbox。"""
        flags.assert_no_bypass(argv)
        extra = [
            f"--user-data-dir={self.profile_dir}",
            f"--remote-debugging-port={self.port}",
            "--remote-allow-origins=*",
        ]
        if os.environ.get(NO_SANDBOX_ENV) == "1":  # 仅测试/容器环境；正式包以非 root 运行
            extra.append("--no-sandbox")
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.profile_dir, 0o700)
        self.argv = [self.browser, *argv, *extra]
        self._process = subprocess.Popen(
            self.argv,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

    def stop(self) -> None:
        if self._process is not None and self._process.poll() is None:
            self._process.terminate()
            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._process.kill()
        self._process = None


class _WebSocket:
    """最小 websocket 客户端（RFC6455 客户端帧）；纯标准库，够 CDP 用。

    只实现客户端需要的：发送掩码文本/二进制帧，接收服务端帧（支持 7/16/64 位长度）。
    关闭帧出现即视为连接结束。不做分片聚合以外的扩展。
    """

    def __init__(self, host: str, port: int, path: str) -> None:
        self._sock = socket.create_connection((host, port), timeout=8)
        key = base64.b64encode(os.urandom(16)).decode()
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._sock.sendall(request.encode())
        self._read_handshake()

    def _read_handshake(self) -> None:
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise ConnectionError("websocket 握手失败：连接被关闭")
            data += chunk
            if len(data) > 65536:
                raise ConnectionError("websocket 握手响应过大")
        head = data.split(b"\r\n\r\n", 1)[0].decode("latin-1")
        status_line = head.split("\r\n", 1)[0]
        if "101" not in status_line:
            raise ConnectionError(f"websocket 握手未升级：{status_line}")

    def send(self, payload: bytes | str) -> None:
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        header = bytearray([0x81])  # FIN + text
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", length)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", length)
        mask = os.urandom(4)
        header += mask
        header += bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header))

    def recv(self) -> bytes:
        """读一帧消息（聚合分片），返回应用载荷；连接关闭返回 b''。"""
        payload = b""
        while True:
            first = self._recv_exact(2)
            if not first:
                return payload or b""
            fin = first[0] & 0x80
            opcode = first[0] & 0x0F
            masked = first[1] & 0x80
            length = first[1] & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._recv_exact(8))[0]
            mask_key = self._recv_exact(4) if masked else b""
            data = self._recv_exact(length)
            if mask_key:
                data = bytes(b ^ mask_key[i % 4] for i, b in enumerate(data))
            if opcode == 0x8:  # close
                return payload or b""
            payload += data
            if fin:
                return payload

    def _recv_exact(self, size: int) -> bytes:
        chunks = b""
        while len(chunks) < size:
            chunk = self._sock.recv(size - len(chunks))
            if not chunk:
                raise ConnectionError("websocket 连接被关闭")
            chunks += chunk
        return chunks

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass


class CdpClient:
    """CDP 传输：HTTP /json 找页面目标，websocket 发命令（整帧/局部截图、JS 求值、点击）。

    实现机制与参考仓一致（面板读引擎自起浏览器的调试端口），代码为自有实现。
    """

    def __init__(self, port: int) -> None:
        self.port = port
        self._ws: _WebSocket | None = None
        self._lock = threading.Lock()
        self._next_id = 1

    def connect(self) -> None:
        """找 type=page 的调试目标并建立 websocket。"""
        pages = http_get_json(self.port, "/json")
        target = None
        for page in pages:
            if page.get("type") == "page" and page.get("webSocketDebuggerUrl"):
                target = page["webSocketDebuggerUrl"]
                break
        if not target:
            raise ConnectionError("CDP 没有可用的 page 目标")
        from urllib.parse import urlsplit

        parts = urlsplit(target)
        if parts.scheme != "ws" or not parts.hostname or not parts.port or not parts.path:
            raise ConnectionError(f"非法调试地址：{target}")
        self._ws = _WebSocket(parts.hostname, parts.port, parts.path)

    def _command(
        self, method: str, params: dict[str, Any] | None = None, timeout: float = 20.0
    ) -> Any:
        if self._ws is None:
            raise ConnectionError("CDP 未连接")
        ident = self._next_id
        self._next_id += 1
        with self._lock:
            self._ws.send(json.dumps({"id": ident, "method": method, "params": params or {}}))
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                raw = self._ws.recv()
                if not raw:
                    raise ConnectionError("CDP 连接关闭")
                try:
                    message = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if message.get("id") == ident:
                    if "error" in message:
                        raise ConnectionError(f"CDP {method} 失败：{message['error']}")
                    return message.get("result")
            raise TimeoutError(f"CDP {method} 超时")

    def capture(self) -> tuple[bytes, tuple[int, int], tuple[int, int, int, int]]:
        """整帧 PNG + 视口 + 内容区矩形（内容区先用整视口，游戏窗口的 video 矩形后续精化）。"""
        result = self._command("Page.captureScreenshot", {"format": "png"})
        png = base64.b64decode(result["data"])
        viewport = self._viewport()
        return png, viewport, (0, 0, viewport[0], viewport[1])

    def capture_clip(self, x: int, y: int, width: int, height: int) -> bytes:
        """局部截图（用于二维码等页内元素），坐标必须为正整数。"""
        result = self._command(
            "Page.captureScreenshot",
            {
                "format": "png",
                "clip": {"x": x, "y": y, "width": width, "height": height, "scale": 1},
            },
        )
        return base64.b64decode(result["data"])

    def click(self, x: int, y: int) -> None:
        params = {
            "type": "mousePressed",
            "x": int(x),
            "y": int(y),
            "button": "left",
            "clickCount": 1,
        }
        self._command("Input.dispatchMouseEvent", params)
        self._command("Input.dispatchMouseEvent", {**params, "type": "mouseReleased"})

    def navigate(self, url: str) -> None:
        self._command("Page.navigate", {"url": url})

    def evaluate(self, expression: str) -> object:
        """Runtime.evaluate（returnByValue）；表达式必须是可序列化的纯值。"""
        result = self._command(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True, "awaitPromise": True},
        )
        value = (result or {}).get("result", {})
        if value.get("type") == "undefined":
            return None
        return value.get("value")

    def _viewport(self) -> tuple[int, int]:
        value = self.evaluate("[window.innerWidth, window.innerHeight]")
        if isinstance(value, list) and len(value) == 2:
            return int(value[0]), int(value[1])
        return 1280, 720

    def close(self) -> None:
        if self._ws is not None:
            self._ws.close()
            self._ws = None


def http_get_json(port: int, path: str) -> Any:
    """GET 127.0.0.1:<port><path>（只连应用自起浏览器的本机调试端口）。

    用 http.client 而非 urllib.request.urlopen，规避 bandit B310（urlopen 任意 URL），
    且这里本来就只允许回环地址。
    """
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
    conn.request("GET", path)
    response = conn.getresponse()
    try:
        return json.loads(response.read().decode("utf-8"))
    finally:
        conn.close()


def real_driver_factory(
    *,
    browser: str | None = None,
    profile_dir: Path | None = None,
    port: int | None = None,
    target: str = DEFAULT_TARGET,
) -> Callable[[], ChromiumDriver]:
    """构造真实 Chromium 驱动的工厂（浏览器自起，用户零装配）。

    返回的工厂在每次调用时新起一个驱动实例；`build_app` 会在面板后启动它。
    """
    resolved = browser or resolve_browser()
    if not resolved:
        raise RuntimeError(
            "找不到 Chromium：请设置 NARUTO_BROWSER，或随包内置/首装下载 Chrome for Testing"
        )
    profile = (
        Path(profile_dir)
        if profile_dir is not None
        else Path(os.environ.get(PROFILE_ENV, "/vol1/@appdata/com.naruto.fnos/browser/profile"))
    )

    def factory() -> ChromiumDriver:
        launcher = ChromeLauncher(resolved, profile, port=port)
        client = CdpClient(launcher.port)
        driver = ChromiumDriver(launcher=launcher, transport=client)
        return driver

    return factory
