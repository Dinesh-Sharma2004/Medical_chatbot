FROM python:3.11.14-slim-bookworm
ENV PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1    PADDLE_PDX_CACHE_HOME=/models/paddlex HF_HOME=/models/huggingface    OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 && rm -rf /var/lib/apt/lists/*
COPY backend/requirements/ocr.txt /tmp/ocr.txt
RUN --mount=type=cache,target=/root/.cache/pip pip install --no-compile -r /tmp/ocr.txt && pip check
COPY backend /app/backend
RUN useradd --create-home appuser && mkdir -p /models && chown appuser:appuser /models
USER appuser
CMD ["python", "-m", "backend.ocr_worker"]
