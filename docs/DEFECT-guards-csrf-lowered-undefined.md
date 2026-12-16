# 缺陷：`guards.csrf_error` 引用未定义的 `lowered`，所有非 GET 请求崩溃（已修复，2026-12-16 12:22 复核关闭）

- 记录人：测试工程师（负控脚本 `NC-CRASH-*` 抓到）
- 发现时间：2026-12-16T12:15 +08:00
- 严重度：**阻断**（面板所有写接口不可用：改端口、执行一轮、二维码换码、切认证模式、登录全部返回「连接被关闭」）
- 环境：`feat/impl-core-2` HEAD `2ec3f51`（`fix(guards): 反代头按「存在性」判定——空值 X-Forwarded-For 不再被当成直连`）
- 责任角色：后端开发（改 `guards.py` 一行即可）

## 期望

`POST` / `PUT` 带 `X-Naruto-Request: 1` 时，`csrf_error` 返回 `None`（通过），请求按业务语义处理。

## 实际

`src/naruto_fnos/panel/guards.py:139`：

```python
def csrf_error(method, *, headers, running_port) -> str | None:
    if method.upper() in ("GET", "HEAD", "OPTIONS"):
        return None
    if headers.get(REQUEST_HEADER, "").strip() != "1":
        return E_MISSING_REQUEST_HEADER
    origin = lowered.get("origin")  # ← lowered 在这里未定义
```

`lowered` 只在 `is_local_direct`（同文件 L100）里定义过。因此**只要请求带上了正确的
`X-Naruto-Request` 头**，就会抛 `NameError: name 'lowered' is not defined`，
`socketserver` 捕获后直接关闭连接 → 客户端看到 `RemoteDisconnected`，拿不到任何状态码。

## 最小复现（不碰真实数据）

```python
PYTHONPATH=/vol1/work/wt-impl-core2/src python3 - <<'PY'
from naruto_fnos.panel import guards
print(guards.csrf_error('POST', headers={'x-naruto-request': '1'}, running_port=18765))
PY
# 实际：NameError: name 'lowered' is not defined
```

HTTP 层同样的表现（临时实例，`auth.mode=off`）：

```
GET  /api/config          -> 200
POST /api/run             -> RemoteDisconnected（服务端 NameError）
PUT  /api/config/panel    -> RemoteDisconnected
POST /api/qr/refresh      -> RemoteDisconnected
```

## 建议修复

```python
    lowered = {str(key).lower(): value for key, value in headers.items()}
    origin = lowered.get("origin")
```

并补一条单测：`csrf_error('POST', headers={'x-naruto-request': '1',
'Origin': 'https://evil.example'}, running_port=18765) == E_ORIGIN_REJECTED`
（即现在 `tests/test_guards_admin.py:203` 那条用例本应失败——如果它当前是绿的，说明它走的不是这条路径，需一并核对）。

## 与上一轮结论的关系

- 我上轮报的 **`local_only` 空值 `X-Forwarded-For` 放行** 在这笔提交里**已修好**：负控 `NC-A2` 由 FAIL 转 PASS。
- 但同一笔提交引入了本条回归，**修好本条前 PR #6 不得合并**。
- 后端报告的「CI 7/7 绿」对应 `f266d28`；`2ec3f51` 是之后的新提交，它的 CI 结论需以实际 run 为准。

## 验收

修好后负控应为 `pending=0 && fail=0`；届时我才同意把 `--strict` 接成阻塞门禁。

## 关闭记录（2026-12-16T12:22 +08:00，测试工程师复核）

- 后端在 `9626560 fix(guards): csrf_error 里 lowered 变量定义漏掉（NameError）` 修好：
  `guards.py:137` 现为 `lowered = {str(key).lower(): value for key, value in headers.items()}`。
- 我在 `wt-impl-core2` 的 `9626560` 上复测：`NC-CRASH-*` 全部消失，非 GET 请求恢复 403/401/409 语义。
- 同一次复测里 `local_only` 空值 `X-Forwarded-For` 也已修好（`NC-A2` PASS）。
- **负控整体结果：`pass=23 gap=0 pending=0 fail=0`，`--strict` 退出码 0。**
- 结论：本条**关闭**；本文件保留为「门禁抓到真回归」的现场记录。
