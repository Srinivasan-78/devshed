# Digest from `docker buildx imagetools inspect python:3.15-slim` (2026-12-19); bump tag and digest together.
FROM python:3.15-slim@sha256:5983850b940f437e4bd323858be75fbdcca783d988d0101e4de0b7f4c56d74f5

RUN useradd --create-home --shell /bin/bash appuser
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=appuser:appuser main.py pdf_work.py ./
USER appuser

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')" || exit 1

# Past 16 open connections uvicorn answers 503 instead of queueing; PDF work itself is
# capped by MAX_CONCURRENT_PDF_JOBS and PDF_WORK_TIMEOUT_S in main.py (work runs in pdf_work.py).
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--limit-concurrency", "16"]
