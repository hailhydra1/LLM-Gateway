FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    EMBEDDING_MODEL_DIR=/opt/model \
    ENVIRONMENT=production

WORKDIR /srv

COPY pyproject.toml ./
COPY app ./app
RUN pip install --no-cache-dir . \
 && python -m app.cache.model_files "$EMBEDDING_MODEL_DIR" \
 && useradd --system --uid 1000 gateway

USER gateway

EXPOSE 8000
# hosts such as Render say which port to listen on through $PORT
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
