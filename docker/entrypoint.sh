#!/bin/sh
# Container entry point.
#   web     apply migrations, then serve the application with gunicorn
#   worker  run background jobs (reminders, routines, recall imports)
#   *       run any other command, e.g. "python manage.py createsuperuser"
set -e

if [ -z "$SECRET_KEY" ]; then
    echo "SECRET_KEY is not set. Generate one with:" >&2
    echo "  python -c 'import secrets; print(secrets.token_urlsafe(50))'" >&2
    exit 1
fi

case "$1" in
    web)
        python manage.py migrate --noinput
        exec gunicorn babybuddy.wsgi:application -c etc/gunicorn.py
        ;;
    worker)
        exec python manage.py run_worker
        ;;
    *)
        exec "$@"
        ;;
esac
