#!/usr/bin/env bash
# =============================================================================
# AI 创意工坊 v4.0 — 一键启动脚本 (macOS / Linux)
# AI Creative Workshop v4.0 — One-Click Startup Script
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# Defaults
MODE="dev"
BACKEND_ONLY=0
API_PORT=8000
WEB_PORT=3000

print_usage() {
  cat <<'EOF'
AI 创意工坊 v4.0 一键启动脚本 / AI Creative Workshop v4.0 Launcher

用法 / Usage:
  ./start.sh [OPTIONS]

选项 / Options:
  --prod              使用生产模式启动前端 (next start；若 .next 缺失则自动 build)
                      Run Next.js in production mode (auto-builds if .next is absent)
  --backend-only      仅启动 FastAPI 后端，不启动前端
                      Start only the FastAPI backend
  --api-port PORT     指定后端 API 端口 (默认: 8000)
                      Set FastAPI backend port (default: 8000)
  --web-port PORT     指定前端 Web 端口 (默认: 3000)
                      Set Next.js web port (default: 3000)
  -h, --help          显示此帮助信息 / Show this help message

示例 / Examples:
  ./start.sh
  ./start.sh --prod
  ./start.sh --backend-only --api-port 8080
  ./start.sh --api-port 8001 --web-port 3001
EOF
}

validate_port() {
  local name="$1"
  local val="$2"
  case "$val" in
    ''|*[!0-9]*)
      echo "[Error] ${name} 必须是 1-65535 之间的数字，当前值: '${val}'" >&2
      exit 1
      ;;
  esac
  if [ "$val" -lt 1 ] || [ "$val" -gt 65535 ]; then
    echo "[Error] ${name} 超出有效范围 (1-65535): ${val}" >&2
    exit 1
  fi
}

# Parse CLI arguments
while [ $# -gt 0 ]; do
  case "$1" in
    --prod)
      MODE="prod"
      shift
      ;;
    --backend-only)
      BACKEND_ONLY=1
      shift
      ;;
    --api-port)
      if [ $# -lt 2 ]; then
        echo "[Error] --api-port 需要提供端口号 / requires a port argument" >&2
        exit 1
      fi
      API_PORT="$2"
      shift 2
      ;;
    --api-port=*)
      API_PORT="${1#*=}"
      shift
      ;;
    --web-port)
      if [ $# -lt 2 ]; then
        echo "[Error] --web-port 需要提供端口号 / requires a port argument" >&2
        exit 1
      fi
      WEB_PORT="$2"
      shift 2
      ;;
    --web-port=*)
      WEB_PORT="${1#*=}"
      shift
      ;;
    -h|--help)
      print_usage
      exit 0
      ;;
    *)
      echo "[Error] 未知参数 / Unknown option: $1" >&2
      echo "" >&2
      print_usage >&2
      exit 1
      ;;
  esac
done

validate_port "--api-port" "$API_PORT"
validate_port "--web-port" "$WEB_PORT"

# Safely load .env if present (never echo secrets)
if [ -f "$SCRIPT_DIR/.env" ]; then
  echo "[start.sh] Loading environment variables from .env ..."
  set -a
  # shellcheck disable=SC1091
  source "$SCRIPT_DIR/.env"
  set +a
fi

# Detect Python interpreter (.venv first, then system python3)
PYTHON_BIN=""
if [ -x "$SCRIPT_DIR/.venv/bin/python" ]; then
  PYTHON_BIN="$SCRIPT_DIR/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN="$(command -v python3)"
else
  echo "[Error] 未找到 Python，请先安装 Python 3.10+ 或创建虚拟环境 .venv。" >&2
  echo "        Python 3.10+ not found. Please install Python or create .venv first." >&2
  exit 1
fi

# Verify uvicorn is installed
if ! "$PYTHON_BIN" -c "import uvicorn" >/dev/null 2>&1; then
  echo "[Error] 当前 Python ($PYTHON_BIN) 尚未安装 uvicorn / FastAPI 依赖。" >&2
  echo "        请先运行 / Please install dependencies:" >&2
  echo '        pip install -e ".[web,llm,agent,ppt]"' >&2
  exit 1
fi

# Check port occupancy helper (macOS lsof / Linux ss)
check_port() {
  local port="$1"
  local label="$2"
  local flag="$3"
  local occupied=0

  if command -v lsof >/dev/null 2>&1; then
    if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
      occupied=1
    fi
  elif command -v ss >/dev/null 2>&1; then
    if ss -tlnH "sport = :$port" 2>/dev/null | grep -q .; then
      occupied=1
    fi
  fi

  if [ "$occupied" -eq 1 ]; then
    echo "[Warning] 端口 ${port} (${label}) 已被其他进程占用！/ Port ${port} (${label}) is already in use!" >&2
    echo "          请先停止占用进程，或使用 ${flag} <其他端口> 指定新端口。" >&2
    echo "          Stop the conflicting process or pass ${flag} <PORT>." >&2
    return 1
  fi
  return 0
}

check_port "$API_PORT" "FastAPI Backend" "--api-port" || exit 1

# Check Node.js / npm if frontend is enabled
if [ "$BACKEND_ONLY" -eq 0 ]; then
  check_port "$WEB_PORT" "Next.js Web UI" "--web-port" || exit 1

  if ! command -v node >/dev/null 2>&1 || ! command -v npm >/dev/null 2>&1; then
    echo "[Error] 未找到 node 或 npm。请先安装 Node.js 20+，或使用 --backend-only 仅启动后端。" >&2
    echo "        node/npm not found. Install Node.js 20+ or run with --backend-only." >&2
    exit 1
  fi

  if [ ! -d "$SCRIPT_DIR/frontend/node_modules" ]; then
    echo "[start.sh] frontend/node_modules 缺失，正在执行 npm install ..."
    (cd "$SCRIPT_DIR/frontend" && npm install)
  fi

  if [ "$MODE" = "prod" ] && [ ! -f "$SCRIPT_DIR/frontend/.next/BUILD_ID" ]; then
    echo "[start.sh] 生产模式检测到 .next 缺失，正在构建前端 (npm run build) ..."
    (
      cd "$SCRIPT_DIR/frontend"
      NEXT_PUBLIC_API_BASE_URL="http://localhost:${API_PORT}" npm run build
    )
  fi
fi

# Process lifecycle management (zero orphaned children on exit)
API_PID=""
WEB_PID=""
CLEANED_UP=0

kill_tree() {
  local pid="$1"
  if [ -z "$pid" ]; then
    return 0
  fi
  if command -v pgrep >/dev/null 2>&1; then
    local children
    children="$(pgrep -P "$pid" 2>/dev/null || true)"
    if [ -n "$children" ]; then
      local child
      for child in $children; do
        kill_tree "$child"
      done
    fi
  fi
  if kill -0 "$pid" 2>/dev/null; then
    kill -TERM "$pid" 2>/dev/null || true
  fi
}

cleanup() {
  if [ "$CLEANED_UP" -eq 1 ]; then
    return 0
  fi
  CLEANED_UP=1

  echo ""
  echo "[start.sh] 正在停止所有服务 / Stopping services..."
  kill_tree "$WEB_PID"
  kill_tree "$API_PID"

  local i alive
  for i in 1 2 3 4 5; do
    alive=0
    if [ -n "$API_PID" ] && kill -0 "$API_PID" 2>/dev/null; then
      alive=1
    fi
    if [ -n "$WEB_PID" ] && kill -0 "$WEB_PID" 2>/dev/null; then
      alive=1
    fi
    if [ "$alive" -eq 0 ]; then
      break
    fi
    sleep 0.2
  done

  if [ -n "$WEB_PID" ] && kill -0 "$WEB_PID" 2>/dev/null; then
    kill -KILL "$WEB_PID" 2>/dev/null || true
  fi
  if [ -n "$API_PID" ] && kill -0 "$API_PID" 2>/dev/null; then
    kill -KILL "$API_PID" 2>/dev/null || true
  fi

  wait 2>/dev/null || true
  echo "[start.sh] 所有服务已安全退出 / All services stopped."
}

trap cleanup INT TERM EXIT

# Start FastAPI backend
echo "[start.sh] Starting FastAPI backend on 0.0.0.0:${API_PORT} (${PYTHON_BIN}) ..."
"$PYTHON_BIN" -m uvicorn src.api.app:app --host 0.0.0.0 --port "$API_PORT" &
API_PID=$!

# Start Next.js frontend
if [ "$BACKEND_ONLY" -eq 0 ]; then
  if [ "$MODE" = "prod" ]; then
    echo "[start.sh] Starting Next.js (production) on port ${WEB_PORT} ..."
    (
      cd "$SCRIPT_DIR/frontend"
      NEXT_PUBLIC_API_BASE_URL="http://localhost:${API_PORT}" exec npm run start -- -p "$WEB_PORT"
    ) &
  else
    echo "[start.sh] Starting Next.js (dev) on port ${WEB_PORT} ..."
    (
      cd "$SCRIPT_DIR/frontend"
      NEXT_PUBLIC_API_BASE_URL="http://localhost:${API_PORT}" exec npm run dev -- -p "$WEB_PORT"
    ) &
  fi
  WEB_PID=$!
fi

echo ""
echo "=================================================================="
echo "  AI 创意工坊 v4.0 已启动 / AI Creative Workshop v4.0 Running"
if [ "$BACKEND_ONLY" -eq 0 ]; then
  echo "  Web UI:   http://localhost:${WEB_PORT}"
fi
echo "  API Docs: http://localhost:${API_PORT}/docs"
echo "  Health:   http://localhost:${API_PORT}/api/health"
echo "  按 Ctrl+C 停止全部服务 / Press Ctrl+C to stop all services"
echo "=================================================================="
echo ""

if [ "$BACKEND_ONLY" -eq 1 ]; then
  wait "$API_PID"
else
  while kill -0 "$API_PID" 2>/dev/null && kill -0 "$WEB_PID" 2>/dev/null; do
    sleep 1
  done
  echo "[start.sh] 检测到子进程退出，正在清理剩余服务 / A child process exited, shutting down..." >&2
fi
