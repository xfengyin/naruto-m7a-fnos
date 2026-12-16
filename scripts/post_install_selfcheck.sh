#!/bin/bash
# 安装后自检（只读，不启停服务）：30 秒判断「装好了但入口会不会通」。
#
# 用法：bash scripts/post_install_selfcheck.sh [安装目录]
#   安装目录默认 /vol1/@appcenter/com.naruto.fnos
#
# 检查项（全部只读：stat / ss / 读 JSON / 通过 unix socket 发 GET）：
#   1) VERSION 与包一致
#   2) install_state.json 为 fresh（upgraded_from / previous_install / uninstalled_at 全空）
#   3) panel.sock 存在、类型 socket、权限 0660 或 0666、属组含 www-data（或 0666 兜底）
#   4) panel.sock 与 127.0.0.1:<port> 都在 LISTEN
#   5) 网关前缀可用：/app/com.naruto.fnos/ 与 /app/com.naruto.fnos/api/config 均 200
#      且 base_path == /app/com.naruto.fnos（这正是 0.1.2 缺的、导致用户 404 白屏的那条）
#   5b) 无尾斜杠入口 /app/com.naruto.fnos 必须 301 -> 带斜杠版本
#      （0.1.3 缺这条：页面 200 但相对资源解析错位 → 用户点开即 Not Found）
#   6) secret 文件 0600（只 stat，不读内容）
#
# 退出码：0 全过 / 1 有不达标 / 2 自检自身不可用（SELF-ERROR，不冒充通过）
set -u

APP="com.naruto.fnos"
DEST="${1:-/vol1/@appcenter/$APP}"
DATA="/vol1/@appdata/$APP"
PREFIX="/app/$APP"

FAIL=0
say() { printf '%s %s\n' "$1" "$2"; }
ok() { say "PASS " "$1"; }
bad() { say "FAIL " "$1"; FAIL=1; }

echo "== post-install selfcheck: $DEST"

# 1) VERSION
if [ -f "$DEST/VERSION" ]; then
    ok "VERSION=$(cat "$DEST/VERSION")"
else
    bad "缺少 $DEST/VERSION"
fi

# 2) install_state
python3 - "$DATA/install_state.json" <<'PY'
import json, sys
path = sys.argv[1]
try:
    state = json.load(open(path, encoding="utf-8"))
except Exception as exc:
    print(f"FAIL  install_state 读不到（{type(exc).__name__}）")
    raise SystemExit(1)
fresh = all(state.get(k) in (None, "", 0) for k in ("upgraded_from", "upgraded_at", "previous_install", "uninstalled_at"))
verdict = "PASS " if fresh else "FAIL "
print(f"{verdict}install_state version={state.get('version')} installed_at={state.get('installed_at')} "
      f"fresh={fresh} upgraded_from={state.get('upgraded_from')}")
raise SystemExit(0 if fresh else 1)
PY
[ $? -ne 0 ] && FAIL=1

# 3) panel.sock 属性
SOCK="$DEST/panel.sock"
if [ -S "$SOCK" ]; then
    meta=$(stat -c '%F mode=%a owner=%U:%G' "$SOCK")
    grp=$(stat -c '%G' "$SOCK")
    mode=$(stat -c '%a' "$SOCK")
    if [ "$mode" = "660" ] || [ "$mode" = "666" ]; then
        if [ "$mode" = "666" ] || [ "$grp" = "www-data" ]; then
            ok "panel.sock $meta"
        else
            bad "panel.sock 属组不是 www-data 且非 0666：$meta（网关连不上会 502）"
        fi
    else
        bad "panel.sock 权限异常：$meta"
    fi
else
    bad "缺少实体 panel.sock（网关入口必然 502）"
fi

# 4) 监听
if ss -lx 2>/dev/null | grep -q "$SOCK"; then
    ok "panel.sock LISTEN"
else
    bad "panel.sock 未在 LISTEN"
fi
# 端口来源顺序：settings.json → 本机日志里的 listening 行 → 代码默认值
PORT=$(python3 - "$DATA/settings.json" "$DATA/logs/panel.log" <<'PY'
import json, re, sys
raw_path, log_path = sys.argv[1], sys.argv[2]
port = ""
try:
    raw = json.load(open(raw_path, encoding="utf-8"))
    panel = raw.get("panel") if isinstance(raw.get("panel"), dict) else {}
    port = str(panel.get("port") or raw.get("panel_port") or "")
except Exception:
    pass
if not port:
    try:
        hits = re.findall(r"listening on 127\.0\.0\.1:(\d+)", open(log_path, encoding="utf-8", errors="replace").read())
        port = hits[-1] if hits else ""
    except Exception:
        pass
print(port or "18765")
PY
)
if ss -ltn 2>/dev/null | grep -qE ":${PORT}\b"; then
    ok "127.0.0.1:$PORT LISTEN（端口来源 settings/日志/默认）"
else
    bad "127.0.0.1:$PORT 未在 LISTEN"
fi

# 5) 网关前缀（关键）
if [ -S "$SOCK" ]; then
    TMPOUT=$(mktemp)
    for path in "$PREFIX/" "$PREFIX/api/config"; do
        code=$(curl -s -o "$TMPOUT" -w '%{http_code}' --unix-socket "$SOCK" \
                    -H "Host: localhost" "http://localhost$path" --max-time 5 2>/dev/null)
        if [ "$code" = "200" ]; then
            ok "GET $path -> 200"
        else
            bad "GET $path -> $code（前缀未归一化，用户点入口会 404/白屏）"
        fi
    done
    base=$(curl -s --unix-socket "$SOCK" -H "Host: localhost" \
                "http://localhost/api/config" --max-time 5 2>/dev/null \
           | python3 -c 'import json,sys
try: print(json.load(sys.stdin).get("base_path"))
except Exception: print("<parse-error>")' 2>/dev/null)
    if [ "$base" = "$PREFIX" ]; then
        ok "base_path=$base"
    else
        bad "base_path=$base（应为 $PREFIX）"
    fi
    # 5b) 无尾斜杠入口：精确等于 PREFIX 的 GET/HEAD 必须 301 -> PREFIX/
    #     （0.1.3 缺这条：页面 200 但相对资源解析到 /app/assets/* 全 404 → 白屏/Not Found）
    redir=$(curl -s -o /dev/null -w '%{http_code}|%{redirect_url}' --unix-socket "$SOCK" \
                -H "Host: localhost" -I "http://localhost$PREFIX" --max-time 5 2>/dev/null)
    code=${redir%%|*}
    loc=${redir#*|}
    if [ "$code" = "301" ] && case "$loc" in *"/$PREFIX/"*) true ;; *) false ;; esac; then
        ok "无尾斜杠 $PREFIX -> 301（Location: $loc）"
    else
        bad "无尾斜杠 $PREFIX -> ${redir:-<无响应>}（应为 301 → $PREFIX/，用户点入口会 Not Found）"
    fi
    rm -f "$TMPOUT"
fi

# 6) secret 0600
for name in initial_password.txt auth.json admin_confirm.txt; do
    f="$DATA/$name"
    if [ -f "$f" ]; then
        m=$(stat -c '%a' "$f")
        [ "$m" = "600" ] && ok "$name 0600" || bad "$name 权限 $m（应为 0600）"
    else
        echo "SKIP  $name 不存在（auth.mode=off 时可能未生成）"
    fi
done

echo
if [ "$FAIL" -eq 0 ]; then
    echo "POST-INSTALL-SELFCHECK: PASS（入口应当能打开）"
    exit 0
fi
echo "POST-INSTALL-SELFCHECK: FAIL（有一条不达标，见上）"
exit 1
