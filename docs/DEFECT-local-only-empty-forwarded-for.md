# 缺陷：`local_only` 把空值 `X-Forwarded-For:` 当作「没有反代」而放行

- 记录人：测试工程师（负控脚本自动发现）
- 发现时间：2026-12-16T11:52 +08:00
- 严重度：中高（`local_only` 档的隔离语义被削弱；默认档 `off` 不受影响，但用户一旦切到
  `local_only` 会以为「远端需要密码」，而某些反代形态下并非如此）
- 环境：`feat/impl-core` 合入后的 main（`826b8ce`），`src/naruto_fnos/panel/server.py`
- 责任角色：后端开发（`feat/impl-core-2` 正在改 `is_local_direct`，建议一并修掉）
- 证据：`python3 scripts/gate_negative_controls.py` → `NC-A2` FAIL，
  `带 X-Forwarded-For(空值) 的请求应要求密码，实际 200`

## 期望

`auth.mode=local_only` 时，只有「回环直连 **且** 没有任何反代痕迹」的请求免密。
**反代头只要出现（即使值为空）就说明经过了代理**，必须要求密码；无法确定来源一律要求密码。

## 实际

```python
# src/naruto_fnos/panel/server.py
def auth_required(mode, client_ip, forwarded_for):
    if mode == config.AUTH_MODE_LOCAL_ONLY:
        direct = client_ip in ("127.0.0.1", "::1") and not forwarded_for
        return not direct
```

`forwarded_for = self.headers.get("X-Forwarded-For")`，空字符串是 falsy → `not forwarded_for` 为真
→ 判为「本机直连」→ 免密放行。

## 最小复现

1. 临时数据目录（不碰真实数据）：`settings.json` 的 `auth.mode=local_only`。
2. 起面板实例，请求
   `GET /api/config`，头 `X-Forwarded-For: `（空值）→ 实测 **200**，期望 **401**。
3. 同一实例带 `X-Forwarded-For: 203.0.113.9` → **401**（正常），说明只有「空值」这一格漏了。

## 同类风险（同一处代码，建议一起修）

1. 只认 `X-Forwarded-For`；`X-Real-IP`、`Forwarded`、`Via`、`X-Forwarded-Host`/`-Proto` 都不看。
2. 没有 Host 判定：经入口访问时 Host 是 NAS 域名，现在不参与判断。
3. 没有入口前缀判定：`/app/com.naruto.fnos/api/...` 形态不参与判断。
4. socket 网关（`transport=unix`）的反代对端就是回环，若它不注入任何反代头，
   会被判成本机直连 —— **这正是 `local_only` 设计上最危险的形态**，须在阶段 5 实测头注入。

## 建议修复

按架构师 §8 的 `is_local_direct`：

```python
def is_local_direct(req, base_path: str, running_port: int) -> bool:
    if req.peer_ip not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
        return False
    for header in (
        "X-Forwarded-For",
        "X-Forwarded-Host",
        "X-Forwarded-Proto",
        "X-Real-IP",
        "Forwarded",
        "Via",
    ):
        if header in req.headers:  # 出现即算（含空值）
            return False
    if base_path and req.path.startswith(base_path):
        return False
    host, _, port = req.headers.get("Host", "").rpartition(":")
    if host.strip("[]") not in ("127.0.0.1", "localhost", "::1"):
        return False
    if port and int(port) != running_port:
        return False
    origin = req.headers.get("Origin")
    if origin and not _origin_is_loopback(origin):
        return False
    return True
```

## 验收

修完之后 `NC-A2` 必须转 PASS：五组头（XFF 有值、XFF 空值、X-Real-IP、Forwarded、Via）
全部要求密码，纯直连仍免密。阶段 5 `run14` 按 `docs/stage5-acceptance-spec.md` 的三态矩阵复测。
