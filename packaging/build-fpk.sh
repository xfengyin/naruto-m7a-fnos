#!/bin/bash
# FPK 构建脚本（占位）。
#
# 口径：用 fnpack 打包，不用 FPK Studio；在 fnOS 主机上手工执行，不在 CI 跑。
# 用法（落地后）：packaging/build-fpk.sh <版本号>
set -euo pipefail

VERSION="${1:?用法: build-fpk.sh <版本号，如 0.1.0>}"
ROOT="$(cd "$(dirname "$0")" && pwd)"
WORKDIR="$(mktemp -d)"

echo "准备构建 $VERSION（临时目录 $WORKDIR）"
cp -a "$ROOT/fpk/." "$WORKDIR/"
sed -i "s/^version  *=.*/version               = $VERSION/" "$WORKDIR/manifest"

echo "TODO: 待外壳任务落地后接入 fnpack build"
echo "预期产物：com.naruto.fnos_${VERSION}.fpk"
rm -rf "$WORKDIR"
exit 1
