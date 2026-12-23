ARG PYTHON_IMAGE=python:3.13-slim
FROM ${PYTHON_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CHAT_HOST=0.0.0.0 \
    CHAT_PORT=8787 \
    CHAT_DATA_DIR=/data \
    TZ=Asia/Shanghai

WORKDIR /app

COPY chatroom ./chatroom
COPY models ./models
COPY requirements.txt ./
COPY server.py manage.py chat.py mcp_server.py ./

RUN pip install --no-cache-dir -r requirements.txt

RUN useradd --create-home --uid 10001 appuser \
    && mkdir -p /data \
    && chown -R appuser:appuser /data /app

USER appuser

VOLUME ["/data"]
EXPOSE 8787 8788

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD python -c "import http.client; c=http.client.HTTPConnection('127.0.0.1', 8787, timeout=2); c.request('GET', '/api/health'); r=c.getresponse(); raise SystemExit(0 if r.status == 200 else 1)"

CMD ["python", "server.py"]
