"""心跳侧的本机轻量调用：让 cron tick 触发「面板进程」采集一帧。

为什么不让 cron 自己启动浏览器：Chromium 由面板进程持有，cron 每分鐘重启一次
浏览器既慢又会丢会话。这里只发一个本机回环请求，由面板进程执行采集——
**只采集，不点击**，且失败只记一行，不重试风暴。
"""

from __future__ import annotations

import http.client
import json
import os
from pathlib import Path

from naruto_fnos import config

APPNAME = "com.naruto.fnos"


def data_dir() -> Path:
    """与面板一致的数据目录解析。"""
    return Path(
        os.environ.get("NARUTO_DATA_DIR")
        or os.environ.get("TRIM_PKGVAR")
        or f"/vol1/@appdata/{APPNAME}"
    )


def resolve_port() -> int | None:
    """从 settings.json 解析面板端口；解析不到返回 None（不猜）。"""
    try:
        return config.load_panel_config(data_dir()).port
    except config.ConfigError:
        return None


def ping(timeout: float = 5.0) -> str:
    """向本机面板发一次心跳；返回结果标记（供调度日志记录）。"""
    port = resolve_port()
    if port is None:
        return "skipped:no_port"
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(
            "POST",
            "/api/heartbeat",
            body=b"{}",
            headers={"Content-Type": "application/json", "X-Naruto-Request": "1"},
        )
        response = conn.getresponse()
        raw = response.read()
        if response.status != 200:
            return f"rejected:{response.status}"
        payload = json.loads(raw or b"{}")
        return f"ok:{payload.get('driver_status', 'unknown')}"
    except (OSError, ValueError) as exc:
        return f"error:{type(exc).__name__}"
    finally:
        conn.close()
