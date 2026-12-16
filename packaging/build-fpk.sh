#!/bin/bash
# FPK 构建脚本：把仓库里的 Python 包与前端静态资源装进 FPK 布局，再调 fnpack。
#
# 口径：用 fnpack 打包，不用 FPK Studio；**只在 fnOS 主机上手工执行，不在 CI 跑**
# （CI 只做 lint/单测/面板静态检查，见 .github/workflows/ci.yml）。
#
# 用法：packaging/build-fpk.sh <版本号，如 0.1.0> [输出目录]
set -euo pipefail

VERSION="${1:?用法: build-fpk.sh <版本号> [输出目录]}"
OUTDIR="${2:-$(cd "$(dirname "$0")/.." && pwd)/dist}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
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

echo "== 调用 fnpack"
cd "$WORKDIR"
fnpack build --nosign -d com.naruto.fnos

mkdir -p "$OUTDIR"
cp -a "$WORKDIR/com.naruto.fnos.fpk" "$OUTDIR/com.naruto.fnos_${VERSION}.fpk"
echo "== 产物：$OUTDIR/com.naruto.fnos_${VERSION}.fpk"
sha256sum "$OUTDIR/com.naruto.fnos_${VERSION}.fpk"
