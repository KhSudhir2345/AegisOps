FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/
COPY config/ ./config/

RUN useradd --uid 10001 --create-home aiops && mkdir -p /data && chown aiops /data
USER 10001

ENV DATA_DIR=/data \
    PYTHONUNBUFFERED=1

EXPOSE 8000

CMD ["python", "-m", "app.main"]
