#!/usr/bin/env bash
# 一键创建 GitHub 仓库并推送（需先执行 gh auth login）
# 用法：./deploy.sh [仓库名]，默认仓库名 iptv-live-auto
set -euo pipefail

REPO_NAME="${1:-iptv-live-auto}"
cd "$(dirname "$0")"

if ! gh auth status >/dev/null 2>&1; then
  echo "尚未登录 GitHub，请先执行：gh auth login" >&2
  exit 1
fi

USERNAME="$(gh api user --jq .login)"
echo "GitHub 用户：$USERNAME"

if gh repo view "$USERNAME/$REPO_NAME" >/dev/null 2>&1; then
  echo "仓库已存在：$USERNAME/$REPO_NAME"
else
  gh repo create "$REPO_NAME" --public \
    --description "央视+影视直播源，GitHub Actions 每日自动更新"
  echo "已创建仓库：$USERNAME/$REPO_NAME"
fi

if [ ! -d .git ]; then
  git init -q
fi
git branch -M main
git config user.name "$USERNAME"
git config user.email "$(gh api user --jq '.email // empty' | grep . || echo "$USERNAME@users.noreply.github.com")"

# 使用 gh 作为凭据助手，避免明文 token 写入 .git/config
gh auth setup-git
git remote remove origin 2>/dev/null || true
git remote add origin "https://github.com/$USERNAME/$REPO_NAME.git"

git add -A
if git diff --cached --quiet; then
  echo "无新增改动，直接推送现有提交"
else
  git commit -m "init: 央视+影视直播源与每日自动更新"
fi
git push -u origin main

echo ""
echo "=== 部署完成 ==="
echo "仓库地址：https://github.com/$USERNAME/$REPO_NAME"
echo "M3U 订阅：https://raw.githubusercontent.com/$USERNAME/$REPO_NAME/main/live.m3u"
echo "TXT 订阅：https://raw.githubusercontent.com/$USERNAME/$REPO_NAME/main/live.txt"
echo "手动触发：https://github.com/$USERNAME/$REPO_NAME/actions/workflows/daily-update.yml"
