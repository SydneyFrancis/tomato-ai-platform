FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app/ app/
USER nobody
# Idle connections stay open longer than their callers keep them (gateway 90 s, Caddy 120 s). Otherwise a caller
# can send a request on a connection that is just being closed, and that request fails.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port 8001 --timeout-keep-alive 180"]
