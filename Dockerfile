FROM python:3.12-slim

WORKDIR /app

# System-Pakete + Playwright/Chromium (Arm-kompatibel)
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates libatomic1 \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt /app/backend/requirements.txt
RUN python -m pip install --no-cache-dir -r /app/backend/requirements.txt \
    && python -m playwright install --with-deps chromium

# App + Daten (Suchmaschine, .xlsm, static)
COPY . /app

ENV PYTHONUNBUFFERED=1 \
    SUCHMASCHINE_PATH=/app/backend/Suchmaschine

EXPOSE 8799

CMD ["sh", "-c", "cd /app/backend && uvicorn main:app --host 0.0.0.0 --port 8799"]