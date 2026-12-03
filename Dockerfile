# LittleYears container image.
#
# Static assets are committed (see /static), so the image only needs Python.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_SETTINGS_MODULE=babybuddy.settings.base \
    DB_NAME=/data/db.sqlite3 \
    MEDIA_ROOT=/data/media \
    PRIVATE_MEDIA_ROOT=/data/private

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends gettext \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN python manage.py compilemessages -v 0 \
    && useradd --system --home /app --uid 1000 littleyears \
    && mkdir -p /data \
    && chown -R littleyears /data

USER littleyears
VOLUME ["/data"]
EXPOSE 8000

ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["web"]
