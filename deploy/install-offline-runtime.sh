#!/usr/bin/env bash
# AgenticOS 离线运行时安装脚本（无需外网、无需 docker build）
#
# 用途：把本包内的 Python wheels / Playwright 浏览器 / 嵌入模型 安装到目标机，
# 让后端能在断网环境直接跑起来。
#
# 前提：目标机已有 Python 3.13（与 backend/pyproject.toml 的 requires-python 一致）。
#       Python 本身不在包内 —— 若目标机没有，请先离线安装 python3.13。
#
# 用法：
#   bash runtime/install-offline-runtime.sh                    # 装到 <包根>/.venv
#   bash runtime/install-offline-runtime.sh --venv /opt/agenticos/.venv
#   bash runtime/install-offline-runtime.sh --check            # 只检查不安装
#
# 安装内容：
#   1. Python 依赖：runtime/wheels/ 全量离线安装（含 fastembed + onnxruntime）
#   2. Playwright 浏览器：runtime/playwright/ → ~/.cache/ms-playwright
#   3. 嵌入模型：data/hf-cache/fastembed/ 已在包内，无需额外安装（运行时自动读取）
set -euo pipefail

PKG_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WHEELS_DIR="$PKG_ROOT/runtime/wheels"
PW_DIR="$PKG_ROOT/runtime/playwright"
MODEL_DIR="$PKG_ROOT/data/hf-cache/fastembed"
VENV_DIR="$PKG_ROOT/.venv"
PW_TARGET="${PLAYWRIGHT_BROWSERS_PATH:-$HOME/.cache/ms-playwright}"
CHECK_ONLY=0

while [ $# -gt 0 ]; do
  case "$1" in
    --venv) VENV_DIR="$2"; shift 2 ;;
    --check) CHECK_ONLY=1; shift ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

say() { printf '\n[%s] %s\n' "$1" "$2"; }

# ── 0. 前置检查 ─────────────────────────────────────────────────────
say 0/3 "检查包内容"
missing=0
for d in "$WHEELS_DIR" "$PW_DIR" "$MODEL_DIR"; do
  if [ -d "$d" ]; then
    printf '  OK   %-42s %s\n' "${d#$PKG_ROOT/}" "$(du -sh "$d" | cut -f1)"
  else
    printf '  MISS %s\n' "${d#$PKG_ROOT/}"; missing=1
  fi
done
[ "$missing" -eq 0 ] || { echo "包内容不完整，中止。" >&2; exit 1; }

if ! command -v python3.13 >/dev/null 2>&1 && ! command -v python3 >/dev/null 2>&1; then
  echo "找不到 python3.13/python3 —— 请先离线安装 Python 3.13" >&2
  exit 1
fi
PY_BIN="$(command -v python3.13 || command -v python3)"
PY_VER="$("$PY_BIN" -c 'import sys;print("%d.%d"%sys.version_info[:2])')"
echo "  python: $PY_BIN ($PY_VER)"

# 硬性要求 3.13：runtime/wheels 里 aiohttp / onnxruntime / pydantic-core 等
# 都是 cp313 标签的二进制轮子，3.14 下 pip 会直接 "No matching distribution"。
# 这里提前失败并给出可执行的修复建议，而不是让 pip 在 3.14 上抛一堆噪音。
if [ "$PY_VER" != "3.13" ]; then
  cat >&2 <<EOF
错误：本包的二进制轮子是 CPython 3.13 专属，当前 $PY_BIN 是 $PY_VER。

修复方式（任选其一）：
  1) 安装 Python 3.13 后用 --venv 指定解释器：
       bash runtime/install-offline-runtime.sh --venv /opt/agenticos/.venv
     并在 PATH 里放 python3.13；
  2) 若已有 3.13 但不在 PATH：
       PATH=/path/to/python3.13/bin:\$PATH bash runtime/install-offline-runtime.sh
  3) 若目标机只能用其他版本，需要在有网的机器上重新下载对应轮子：
       pip download -r runtime/requirements.txt -d runtime/wheels
EOF
  exit 1
fi

[ "$CHECK_ONLY" -eq 1 ] && { say done "仅检查模式，未做修改"; exit 0; }

# ── 1. Python 依赖（离线） ───────────────────────────────────────────
say 1/3 "安装 Python 依赖到 $VENV_DIR"
if [ ! -x "$VENV_DIR/bin/python" ]; then
  "$PY_BIN" -m venv "$VENV_DIR"
fi
# --no-index 保证全程不碰网络：漏了哪个轮子会立刻失败，而不是悄悄联网。
"$VENV_DIR/bin/python" -m pip install \
  --no-index --find-links "$WHEELS_DIR" \
  --disable-pip-version-check --no-cache-dir \
  -r "$PKG_ROOT/runtime/requirements.txt"
echo "  OK 依赖安装完成"

# ── 2. Playwright 浏览器 ─────────────────────────────────────────────
say 2/3 "安装 Playwright 浏览器到 $PW_TARGET"
mkdir -p "$PW_TARGET"
cp -a "$PW_DIR"/. "$PW_TARGET"/
# 浏览器目录名带版本号（chromium-1255），playwright 按版本查找，不能改名。
echo "  OK $(ls -d "$PW_TARGET"/chromium-* 2>/dev/null | xargs -n1 basename | tr '\n' ' ')"

# ── 3. 嵌入模型 ──────────────────────────────────────────────────────
say 3/3 "嵌入模型（已随包，无需安装）"
echo "  cache: $MODEL_DIR"
echo "  运行时通过 FASTEMBED_CACHE_PATH 或自动回落读取（见 local_embedder._fastembed_cache_dir）"

cat <<EOF

完成。启动前请确认环境变量（示例）：
  export FASTEMBED_CACHE_PATH="$MODEL_DIR"
  export PLAYWRIGHT_BROWSERS_PATH="$PW_TARGET"
  export KNOWLEDGE_EMBEDDING_LOCAL_MODEL=BAAI/bge-small-zh-v1.5
  export KNOWLEDGE_EMBEDDING_LOCAL_DIMENSIONS=512

自检：
  "$VENV_DIR/bin/python" -c "from fastembed import TextEmbedding; print(len(list(TextEmbedding('BAAI/bge-small-zh-v1.5').embed(['ok']))[0]))"
EOF
