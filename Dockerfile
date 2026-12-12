FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 SONASETU_DATA=/data
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY sonasetu ./sonasetu
COPY web ./web
RUN mkdir -p /data
EXPOSE 8000
# One worker: views are rebuilt in memory from the ledger, so a single process owns the data.
CMD ["sh", "-c", "uvicorn sonasetu.app:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --proxy-headers --forwarded-allow-ips='*'"]
