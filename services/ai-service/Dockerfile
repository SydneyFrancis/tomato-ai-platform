FROM python:3.12-slim

WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# The files that app/tokens.py counts tokens with
ENV TIKTOKEN_CACHE_DIR=/srv/tiktoken
RUN python -c "import tiktoken; [tiktoken.get_encoding(n) for n in ('cl100k_base', 'o200k_base')]"

COPY app/ app/
USER nobody

EXPOSE 8000

# Idle connections stay open longer than their callers keep them (gateway 90 s, Caddy 120 s). Otherwise a caller
# can send a request on a connection that is just being closed, and that request fails.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --loop uvloop --timeout-keep-alive 180 --workers ${WEB_CONCURRENCY:-1}"]
