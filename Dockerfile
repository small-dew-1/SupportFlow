# 智能客服系统 — Docker 多阶段构建
# 目标：生产镜像尽量精简，开发镜像包含调试工具

# ── 阶段 1：基础环境 ──────────────────────────────────────────────────────────
FROM python:3.12-slim AS base

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app

# ── 阶段 2：安装 Python 依赖 ──────────────────────────────────────────────────
FROM base AS dependencies

COPY requirements.txt .
RUN pip install --upgrade pip && \
    sed '/^# DEV_AND_EVAL/,$d' requirements.txt > /tmp/runtime.txt && \
    pip install -r /tmp/runtime.txt

# 预下载 ChromaDB 内置的 ONNX embedding 模型（~79MB），避免运行时下载超时
RUN python - <<'PY'
import pathlib
import shutil
import tarfile
import urllib.request

url = "https://chroma-onnx-models.s3.amazonaws.com/all-MiniLM-L6-v2/onnx.tar.gz"
dest_dir = pathlib.Path("/root/.cache/chroma/onnx_models/all-MiniLM-L6-v2")
dest_dir.mkdir(parents=True, exist_ok=True)
archive = dest_dir / "onnx.tar.gz"

with urllib.request.urlopen(url, timeout=60) as response, open(archive, "wb") as target:
    shutil.copyfileobj(response, target)

with tarfile.open(archive, "r:gz") as tar:
    tar.extractall(dest_dir)

archive.unlink()
PY

# ── 阶段 3：生产镜像 ──────────────────────────────────────────────────────────
FROM base AS production

# 非 root 用户运行。先创建用户，后续 COPY 直接带 owner，避免 chown -R 复制出额外大层。
RUN useradd -m -u 1000 echomind

# 从依赖阶段复制已安装的包
COPY --from=dependencies /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=dependencies /usr/local/bin /usr/local/bin
# 复制预下载的 ONNX 模型缓存
COPY --from=dependencies --chown=echomind:echomind /root/.cache/chroma /home/echomind/.cache/chroma

# 复制应用代码
COPY --chown=echomind:echomind . .

# 创建必要目录，只调整运行期需要写入的目录权限，避免递归 chown 整个应用。
RUN mkdir -p /app/data/chroma /app/logs /app/config && \
    chown echomind:echomind /app/data /app/data/chroma /app/logs /app/config
USER echomind

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health', timeout=5).read()"

CMD ["python", "-m", "uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]

# ── 阶段 4：开发镜像 ──────────────────────────────────────────────────────────
FROM dependencies AS development
RUN pip install -r requirements.txt

COPY . .

RUN mkdir -p /app/data/chroma /app/logs /app/config /app/tests && \
    chmod -R 777 /app/data /app/logs

EXPOSE 8000

CMD ["python", "-m", "uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload"]


# 网页 Retail 评测的官方模拟用户和裁判使用独立虚拟环境。
FROM base AS tau-worker
RUN python - <<'PY'
import hashlib
import pathlib
import urllib.request
import zipfile
revision = "fc0055dc4e0a316c3f83133267fbd6faaa770992"
archive = pathlib.Path("/tmp/tau.zip")
urllib.request.urlretrieve(f"https://codeload.github.com/sierra-research/tau2-bench/zip/{revision}", archive)
if hashlib.sha256(archive.read_bytes()).hexdigest() != "b3da0677f8c3fb11bc68016810f30c36c7b547b44f733b4779147db84ebe82ae":
    raise ValueError("τ² archive checksum mismatch")
with zipfile.ZipFile(archive) as source:
    source.extractall("/tmp")
pathlib.Path(f"/tmp/tau2-bench-{revision}").rename("/tmp/tau-src")
PY
RUN python -m venv /opt/tau-venv && /opt/tau-venv/bin/pip install /tmp/tau-src

FROM production AS evaluation-web
COPY --from=tau-worker /opt/tau-venv /opt/tau-venv
COPY --from=tau-worker /tmp/tau-src/data /opt/tau-data
ENV TAU2_DATA_DIR=/opt/tau-data SUPPORTFLOW_TAU_PYTHON=/opt/tau-venv/bin/python LITELLM_LOCAL_MODEL_COST_MAP=True
