FROM python:3.12-slim

WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ app/

EXPOSE 8000

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${TOMATO_LISTEN_PORT:-8000} --loop uvloop --workers ${WEB_CONCURRENCY:-1}"]
