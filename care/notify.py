# -*- coding: utf-8 -*-
"""
Reminders: an in-app inbox for every user, plus optional push delivery.

The inbox always works. When the ntfy integration is enabled, a reminder is
also pushed, once per firing (not once per recipient, since the household
shares one topic). Push delivery runs as a background job so a slow or
unreachable server never delays the change that caused the reminder.
"""

from django.db import IntegrityError, transaction

from care.models import Notification


def send(user, title, body="", link="", dedupe_key="", external_key=None):
    try:
        with transaction.atomic():
            notification = Notification.objects.create(
                user=user,
                title=title[:200],
                body=body[:500],
                link=link[:200],
                dedupe_key=dedupe_key[:200],
            )
    except IntegrityError:
        return None
    key = external_key or (dedupe_key.rsplit(":", 1)[0] if dedupe_key else None)
    if key:
        schedule_push(title, body, link, key)
    return notification


def schedule_push(title, body, link, key):
    from django.utils import timezone

    from events.dispatch import schedule
    from integrations.registry import enabled_config

    if enabled_config("ntfy") is None:
        return
    schedule(
        "care.push",
        timezone.now(),
        "push:{}".format(key)[:200],
        {"title": title, "body": body, "link": link},
        max_attempts=6,
    )


def deliver_push(job):
    """Job handler. Raises on failure so the job is retried with backoff."""
    from integrations import registry

    config = registry.enabled_config("ntfy")
    if config is None:
        return {"skipped": "ntfy disabled"}
    provider = registry.get("ntfy")
    try:
        provider.send(
            config, job.payload["title"], job.payload["body"], job.payload["link"]
        )
    except Exception as error:
        config.record_failure(error, retry_after=getattr(error, "retry_after", None))
        raise
    config.record_success()
    return {"sent": True}


def unread_count(user):
    if not getattr(user, "is_authenticated", False):
        return 0
    return Notification.objects.filter(user=user, read_at__isnull=True).count()
