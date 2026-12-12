FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/
COPY config/ ./config/

RUN useradd --uid 10001 --create-home remediator && mkdir -p /data && chown remediator /data
USER 10001

ENV DATA_DIR=/data
EXPOSE 8001

CMD ["python", "-m", "app.main"]
