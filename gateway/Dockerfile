# Video Render 4.3 owner-only Studio gateway (read-only build).
# Build context: the directory produced by gateway/build_context.sh (it adds static/).
FROM python:3.12-slim-bookworm@sha256:1475c4f5b6bcb7d35e57661d6f5d7429ec4041275633c15f2b49350ac898276d
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 STUDIO_STATIC_ROOT=/app/static
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --no-deps --require-hashes --only-binary=:all: -r requirements.txt
COPY studio_owner_gateway ./studio_owner_gateway
COPY static ./static
USER 10001:10001
EXPOSE 8080
CMD ["python", "-m", "uvicorn", "--factory", "studio_owner_gateway.app:create_app", \
     "--host", "0.0.0.0", "--port", "8080", "--no-server-header", "--no-proxy-headers", \
     "--no-access-log", "--timeout-keep-alive", "5", "--h11-max-incomplete-event-size", "16384"]
