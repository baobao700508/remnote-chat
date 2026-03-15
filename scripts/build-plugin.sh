#!/bin/bash
# 构建 Plugin 并复制到 pip 包目录
# 用法: ./scripts/build-plugin.sh
#
# 构建后的文件会被打进 pip wheel，daemon 启动时自动伺服。

set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
PLUGIN_DIR="$PROJECT_DIR/remnote-plugin"
DIST_TARGET="$PROJECT_DIR/src/remnote_chat/plugin_dist"

echo "[build-plugin] 安装依赖..."
cd "$PLUGIN_DIR"
npm install

echo "[build-plugin] 构建 Plugin..."
# 跳过 remnote-plugin validate（可能未安装 SDK CLI）
npx shx rm -rf dist
cross-env NODE_ENV=production npx webpack --color --progress

echo "[build-plugin] 复制到 $DIST_TARGET..."
rm -rf "$DIST_TARGET"
cp -r "$PLUGIN_DIR/dist" "$DIST_TARGET"

echo "[build-plugin] 完成！"
ls -la "$DIST_TARGET"
