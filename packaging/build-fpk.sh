#!/bin/bash
# FPK 构建脚本：把仓库里的 Python 包与前端静态资源装进 FPK 布局，再调 fnpack。
#
# 口径：用 fnpack 打包，不用 FPK Studio。fnpack 由 CI 在 runner 上安装（官方 CDN），
# 也支持在 fnOS 主机上用系统自带的 fnpack 手工执行；两者用同一个脚本，产物一致。
#
# 用法：packaging/build-fpk.sh <版本号，如 0.1.0> [输出目录] [--entry-mode socket|port]
#
# entry-mode 决定 app/ui/config 的入口形态（docs/port-config.md 的 entry_mode 定稿）：
#   socket（默认）：统一网关，与端口解耦，url/gatewayPrefix=/app/com-naruto-fnos（平台短横线形态）
#   port        ：回退方案，protocol=http + port=${port}，依赖应用中心配置项 port
# 备用包用于「socket 网关打不开」时整包替换，不在用户面前现场调网关。
set -euo pipefail

VERSION="${1:?用法: build-fpk.sh <版本号> [输出目录] [--entry-mode socket|port]}"
OUTDIR="${2:-$(cd "$(dirname "$0")/.." && pwd)/dist}"
ENTRY_MODE="socket"
shift 2 2>/dev/null || shift 1
while [ $# -gt 0 ]; do
    case "$1" in
        --entry-mode) ENTRY_MODE="${2:?--entry-mode 需要 socket 或 port}"; shift 2 ;;
        *) echo "未知参数：$1" >&2; exit 2 ;;
    esac
done
case "$ENTRY_MODE" in
    socket|port) ;;
    *) echo "--entry-mode 只能是 socket 或 port，实际：$ENTRY_MODE" >&2; exit 2 ;;
esac
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# 输出目录先转绝对路径：下面会 cd 到临时目录调用 fnpack，相对路径会被解析到临时目录，
# 随后被 trap 清理掉（本脚本踩过这个坑，产物"打包成功"却找不到）。
case "$OUTDIR" in
    /*) : ;;
    *) OUTDIR="$ROOT/$OUTDIR" ;;
esac
mkdir -p "$OUTDIR"
WORKDIR="$(mktemp -d)"
PKG="$WORKDIR/com.naruto.fnos"

cleanup() { rm -rf "$WORKDIR"; }
trap cleanup EXIT

echo "== 准备 FPK 骨架（$VERSION）"
mkdir -p "$PKG"
cp -a "$ROOT/packaging/fpk/." "$PKG/"
sed -i "s/^version  *=.*/version               = $VERSION/" "$PKG/manifest"

echo "== 装入 Python 包（src/naruto_fnos）"
mkdir -p "$PKG/app"
cp -a "$ROOT/src/naruto_fnos" "$PKG/app/"
printf '%s\n' "$VERSION" > "$PKG/app/VERSION"
find "$PKG/app" -name '__pycache__' -type d -prune -exec rm -rf {} +
find "$PKG/app" -name '*.pyc' -delete

echo "== 装入面板静态资源（panel/ → app/panel/web）"
mkdir -p "$PKG/app/panel/web"
if [ -d "$ROOT/panel" ]; then
    find "$ROOT/panel" -maxdepth 1 -name '*.html' -exec cp -a {} "$PKG/app/panel/web/" \;
    if [ -d "$ROOT/panel/assets" ]; then
        cp -a "$ROOT/panel/assets" "$PKG/app/panel/web/assets"
    fi
fi
if [ ! -f "$PKG/app/panel/web/index.html" ]; then
    echo "警告：panel/index.html 缺失，面板将使用内置兜底页面" >&2
fi

echo "== 复制桌面入口 ui/ 到应用目录（manifest desktop_uidir=ui）"
mkdir -p "$PKG/app/ui"
cp -a "$PKG/ui/." "$PKG/app/ui/"

echo "== 入口模式：$ENTRY_MODE"
python3 - "$PKG/app/ui/config" "$ENTRY_MODE" <<'PYENTRY'
import json, sys
path, mode = sys.argv[1], sys.argv[2]
data = json.load(open(path, encoding="utf-8"))
for key, node in (data.get(".url") or {}).items():
    if mode == "socket":
        node["protocol"] = ""
        node["gatewayPrefix"] = "/app/com-naruto-fnos"
        node["gatewaySocket"] = "panel.sock"
        node["url"] = "/app/com-naruto-fnos/"
        node.pop("port", None)
    else:  # port：回退到 ${port}（值来自 wizard/install|config 的 port 字段）
        node["protocol"] = "http"
        node["port"] = "${port}"
        node["url"] = "/"
        node.pop("gatewayPrefix", None)
        node.pop("gatewaySocket", None)
    data[".url"][key] = node
open(path, "w", encoding="utf-8").write(json.dumps(data, ensure_ascii=False, indent=4) + "\n")
print(f"  已写入 {mode} 形态入口")
PYENTRY

# 关于可复现性（实测结论，别再试其它写法）：
# fnpack 在打包 app.tgz 时会把 **它自己的构建时间** 写进每个 tar 头的 mtime
# （同一份源码两次构建：mtime 相差 2 秒、包大小差 6~21 字节、sha256 不同），
# 因此预处理（touch 归一化 mtime / SOURCE_DATE_EPOCH）对它无效 —— 它不读这些。
# ⇒ .fpk 不是逐字节可复现的。交付物身份 = 源提交 + fnpack 版本 + 该次构建的 sha256；
#    门禁不要用「重新构建能否得到相同 sha256」做判据，改用内容自检（verify-fpk.py）。

echo "== 调用 fnpack"
cd "$WORKDIR"
export TZ=UTC
umask 022
fnpack build --nosign -d com.naruto.fnos

mkdir -p "$OUTDIR"
if [ "$ENTRY_MODE" = "socket" ]; then
    SUFFIX=""
else
    SUFFIX="-${ENTRY_MODE}"
fi
cp -a "$WORKDIR/com.naruto.fnos.fpk" "$OUTDIR/com.naruto.fnos_${VERSION}${SUFFIX}.fpk"
echo "== 产物：$OUTDIR/com.naruto.fnos_${VERSION}${SUFFIX}.fpk（entry-mode=$ENTRY_MODE）"
sha256sum "$OUTDIR/com.naruto.fnos_${VERSION}${SUFFIX}.fpk"
