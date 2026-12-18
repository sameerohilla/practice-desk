FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PORT=8080 DESK_DB=/data/desk.sqlite3
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN useradd --uid 1000 --create-home desk && mkdir /data && chown desk:desk /data
COPY --chown=desk:desk desk desk
COPY --chown=desk:desk fixtures fixtures
USER desk
EXPOSE 8080
VOLUME ["/data"]
CMD ["sh", "-c", "exec python -m uvicorn desk.app:app --host 0.0.0.0 --port ${PORT} --workers 1 --timeout-graceful-shutdown 190 --no-access-log"]
