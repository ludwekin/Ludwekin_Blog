#!/usr/bin/env bash
# 构建并发布 ludwekin 博客（Besty0728/fuwari 模板）
# 用法: ./deploy.sh [--no-build]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
KEY="${HOME}/Desktop/229.pem"
HOST="ubuntu@43.163.117.238"
TAR="/tmp/ludwekin-besty-dist.tar.gz"

cd "$ROOT"

if [ "${1:-}" != "--no-build" ]; then
  echo "== 同步浏览量排行 =="
  node scripts/fetch-views.mjs || true
  echo "== 同步 GitHub 贡献图 =="
  node scripts/fetch-github-contributions.mjs || true
  echo "== 构建 =="
  npm run build
fi

echo "== 打包 =="
tar czf "$TAR" -C dist .
scp -i "$KEY" -o StrictHostKeyChecking=no "$TAR" "$HOST:/tmp/"

echo "== 部署到 /var/www/7771212.xyz =="
ssh -i "$KEY" -o StrictHostKeyChecking=no "$HOST" '
  set -e
  rm -rf /tmp/ludwekin-besty && mkdir -p /tmp/ludwekin-besty
  tar xzf /tmp/ludwekin-besty-dist.tar.gz -C /tmp/ludwekin-besty
  sudo find /var/www/7771212.xyz -mindepth 1 -maxdepth 1 -exec rm -rf {} +
  sudo cp -r /tmp/ludwekin-besty/. /var/www/7771212.xyz/
'

echo "== 上线检查 =="
for path in / /archive/ /friends/ /works/ /contact/; do
  curl -s --noproxy '*' -o /dev/null -w "https://7771212.xyz${path} -> %{http_code}\n" "https://7771212.xyz${path}"
done
