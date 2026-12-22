FROM python:3.12-slim-bookworm

ARG INSTALL_SYSTEM_CHROMIUM=1
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    OB_APP_DIR=/app \
    OB_PORT=8765 \
    OB_DISPLAY_MODE=headless \
    OB_SCREEN_SIZE=1920x1080 \
    OB_NOVNC_PORT=6080 \
    OB_DISABLE_DEV_SHM_USAGE=1

RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates \
      curl \
      procps \
      x11-utils \
      libnss3 \
      libnspr4 \
      libatk1.0-0 \
      libatk-bridge2.0-0 \
      libcups2 \
      libdrm2 \
      libdbus-1-3 \
      libxkbcommon0 \
      libxcomposite1 \
      libxdamage1 \
      libxfixes3 \
      libxrandr2 \
      libgbm1 \
      libasound2 \
      libpango-1.0-0 \
      libcairo2 \
      libxshmfence1 \
      libglib2.0-0 \
      fonts-liberation \
      fonts-dejavu-core \
      fonts-wqy-zenhei \
      xvfb \
      fluxbox \
      x11vnc \
      novnc \
      websockify \
    && if [ "${INSTALL_SYSTEM_CHROMIUM}" = "1" ]; then \
         apt-get install -y --no-install-recommends chromium; \
       fi \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY ob/ /app/ob/
COPY static/ /app/static/
COPY run.py /app/run.py
COPY deploy/entrypoint.sh /app/deploy/entrypoint.sh

RUN chmod +x /app/deploy/entrypoint.sh && mkdir -p /app/data /app/kernels

EXPOSE 8765 6080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD curl -fsS "http://127.0.0.1:${OB_PORT:-8765}/api/health" >/dev/null || exit 1

ENTRYPOINT ["/app/deploy/entrypoint.sh"]
