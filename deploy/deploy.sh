#!/usr/bin/env bash
# AgenticOS 一键部署：本地代码同步 → 镜像构建 → 容器重启 → 自动清理旧镜像。
#
# 用法（在项目根目录执行）：
#   bash deploy/deploy.sh                       # 全量部署（代码 + 前端 dist）
#   bash deploy/deploy.sh backend               # 只部署后端代码
#   bash deploy/deploy.sh frontend              # 只部署前端 dist
#   bash deploy/deploy.sh backend frontend path/to/file.py path/to/file.tsx
#
# 环境变量：
#   DEPLOY_HOST        默认 root@8.140.238.226
#   DEPLOY_DIR         默认 /opt/agenticos
#   DEPLOY_AUTO_PRUNE  默认 1；设为 0 关闭构建后自动清理
#
# 为什么自动 prune：多次构建后旧镜像层累积（实测一周 27GB）会把磁盘撑满，
# PostgreSQL checkpoint 写盘失败 → PANIC → 全站 500。每次构建后清悬空镜像，
# 磁盘稳定在 3GB 左右。
set -euo pipefail

HOST="${DEPLOY_HOST:-root@8.140.238.226}"
REMOTE_DIR="${DEPLOY_DIR:-/opt/agenticos}"
AUTO_PRUNE="${DEPLOY_AUTO_PRUNE:-1}"

# 解析参数：backend/frontend 是构建目标，其余是相对项目根的文件路径
TARGETS=()
FILES=()
for arg in "$@"; do
  case "$arg" in
    backend|frontend) TARGETS+=("$arg") ;;
    *) FILES+=("$arg") ;;
  esac
done
if [ "${#TARGETS[@]}" -eq 0 ]; then TARGETS=(backend frontend); fi

# 没显式给文件时，按目标自动打包
if [ "${#FILES[@]}" -eq 0 ]; then
  if [[ " ${TARGETS[*]} " == *" backend "* ]]; then FILES+=(backend/app backend/services backend/tools backend/pyproject.toml backend/uv.lock); fi
  if [[ " ${TARGETS[*]} " == *" frontend "* ]]; then
    echo "构建前端 dist…"
    (cd frontend && npm run build)
    FILES+=(frontend/dist)
  fi
fi

echo "同步 ${#FILES[@]} 个路径到 $HOST:$REMOTE_DIR …"
# --exclude macOS 元数据：._xxx 文件曾让 alembic 报 "null bytes" 起不来
tar -czf - --exclude='._*' --exclude='.DS_Store' "${FILES[@]}" 2>/dev/null   | ssh -o BatchMode=yes "$HOST" "tar -xzf - -C $REMOTE_DIR"

# data/ 静态资源（主题/设计系统/图标库/技能/模板）—— 这些是构建期资源，
# 缺了会让 PPT 渲染成黑块（var(--bg) 解析失败）。运行时数据（workspaces 等）
# 不在此列，由服务器自己持有。
if [ "${DEPLOY_SYNC_DATA:-1}" = "1" ]; then
  echo "同步 data 静态资源…"
  bash "$(dirname "$0")/sync-data-resources.sh"
fi

echo "构建并重启：${TARGETS[*]} …"
SERVICES=""
for t in "${TARGETS[@]}"; do
  if [ "$t" = "backend" ]; then SERVICES="$SERVICES backend worker"; else SERVICES="$SERVICES $t"; fi
done
# 开发模式（有 docker-compose.dev.yml 时）：挂载源码 + uvicorn --reload，
# 只传代码不重建镜像，秒级生效；依赖变更才需要去掉 -f docker-compose.dev.yml 全量 build。
ssh -o BatchMode=yes "$HOST" "cd $REMOTE_DIR/deploy && if [ -f docker-compose.dev.yml ]; then docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --force-recreate $SERVICES; else docker compose build ${TARGETS[*]} && docker compose up -d --force-recreate $SERVICES; fi"

# 等待健康检查
for i in $(seq 1 30); do
  if ssh -o BatchMode=yes "$HOST" 'curl -sf -o /dev/null http://127.0.0.1:10007/api/v1/health/'; then
    echo "健康检查通过"
    break
  fi
  sleep 2
done

if [ "$AUTO_PRUNE" = "1" ]; then
  echo "清理旧镜像与构建缓存…"
  ssh -o BatchMode=yes "$HOST" 'docker image prune -af >/dev/null 2>&1; docker builder prune -af >/dev/null 2>&1; df -h / | tail -1'
fi
