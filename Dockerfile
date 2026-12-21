# =============================================================================
# AI 创意工坊 v4.0 — 后端服务镜像 (FastAPI + Python 3.11-slim)
#
# 默认构建轻量 CPU 镜像（云端 LLM / 生图 / 视频 / 宿主机 Ollama）：
#   docker build -t ai-novel-backend .
#
# 可选启用 GPU 本地模型依赖（例如在容器内运行本地 LiquidAI/d1-2B 或 Diffusers）：
#   docker build --build-arg INSTALL_GPU=true -t ai-novel-backend:gpu .
# =============================================================================
FROM python:3.11-slim

WORKDIR /app

# Install system runtime dependencies (FFmpeg, curl for healthcheck, CJK fonts for PPT/storyboard)
RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg curl && \
    (apt-get install -y --no-install-recommends fonts-noto-cjk || \
     apt-get install -y --no-install-recommends fonts-wqy-zenhei || true) && \
    rm -rf /var/lib/apt/lists/*

# Copy application metadata and source
COPY pyproject.toml README.md main.py mcp_server.py config.yaml ./
COPY src/ ./src/

# Install lightweight cloud/CPU extras by default; optionally install [gpu] for local d1-2B / Diffusers
ARG INSTALL_GPU=false
RUN pip install --no-cache-dir -e ".[web,llm,gemini,agent,ppt,cloud-image,cloud-video]" && \
    if [ "$INSTALL_GPU" = "true" ]; then \
        pip install --no-cache-dir -e ".[gpu]"; \
    fi

# Create non-root user and writable workspace / state directories
RUN useradd --create-home --uid 1000 --shell /bin/bash appuser && \
    mkdir -p /app/workspace /data/novel-video && \
    chown -R appuser:appuser /app /data/novel-video

ENV HOME=/data/novel-video \
    AI_NOVEL_USAGE_DB=/data/novel-video/usage.db \
    PYTHONUNBUFFERED=1 \
    API_HOST=0.0.0.0 \
    API_PORT=8000

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1

CMD ["uvicorn", "src.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
