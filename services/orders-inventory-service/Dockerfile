FROM python:3.11-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py storage.py ./

ENV ORDERS_SERVICE_PORT=8003
ENV STORAGE_MODE=db
EXPOSE 8003

CMD ["gunicorn", "--bind", "0.0.0.0:8003", "--workers", "2", "--threads", "4", "--timeout", "15", "app:app"]
