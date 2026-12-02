# RapidOCR imports cv2 and declares the GUI distribution. Repack its wheel
# metadata for the server build; Python code and bundled ONNX files stay intact.
FROM python:3.11.14-slim-bookworm AS headless-ocr
WORKDIR /build
RUN --mount=type=cache,target=/root/.cache/pip pip install wheel==0.45.1 \
    && pip download --only-binary=:all: --no-deps rapidocr-onnxruntime==1.2.3 \
    && wheel unpack *.whl \
    && grep -q '^Requires-Dist: opencv-python ' rapidocr_onnxruntime-*/rapidocr_onnxruntime-*.dist-info/METADATA \
    && sed -i 's/^Requires-Dist: opencv-python /Requires-Dist: opencv-python-headless /' rapidocr_onnxruntime-*/rapidocr_onnxruntime-*.dist-info/METADATA \
    && mkdir -p /wheels && wheel pack rapidocr_onnxruntime-*/ -d /wheels

FROM python:3.11.14-slim-bookworm AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=8000 \
    DB_FAISS_BASE=/app/vectorstore \
    HF_HOME=/tmp/huggingface \
    XDG_CACHE_HOME=/tmp/.cache

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends poppler-utils libgomp1 libstdc++6 \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements/ /app/backend/requirements/
COPY backend/constraints-linux-py311.txt backend/requirements.txt /app/backend/
RUN --mount=from=headless-ocr,source=/wheels,target=/ocr-wheels --mount=type=cache,target=/root/.cache/pip pip install --no-compile /ocr-wheels/*.whl \
    -c backend/constraints-linux-py311.txt -r backend/requirements.txt && pip check

COPY backend /app/backend

RUN useradd --create-home --shell /bin/bash appuser \
    && mkdir -p /app/vectorstore /app/backend/data \
    && chown -R appuser:appuser /app

RUN mkdir -p /app/.cache/huggingface && chown -R appuser:appuser /app/.cache
USER appuser
RUN python -c "import cv2, pdf2image, pypdfium2; from rapidocr_onnxruntime import RapidOCR; RapidOCR()"

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.environ['PORT']+'/api/health', timeout=3).close()"

CMD ["sh", "-c", "uvicorn backend.main:app --host 0.0.0.0 --port ${PORT} --workers ${UVICORN_WORKERS:-1} --proxy-headers --no-access-log"]
