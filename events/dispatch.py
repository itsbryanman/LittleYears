# -*- coding: utf-8 -*-
"""Outbox processing and durable jobs."""

import datetime
import logging

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from events.context import acting
from events.models import Job, OutboxEvent

logger = logging.getLogger(__name__)

OUTBOX_MAX_ATTEMPTS = 6
JOB_LOCK = datetime.timedelta(minutes=5)
RETENTION = datetime.timedelta(days=30)

_subscribers = []
_job_handlers = {}


def subscribe(handler):
    """
    Register ``handler(event)`` to receive every outbox event. Handlers run
    in the event's own transaction and must be idempotent: after a crash an
    event may be delivered again.
    """
    if handler not in _subscribers:
        _subscribers.append(handler)
    return handler


def backoff(attempts):
    return datetime.timedelta(minutes=min(2 ** max(attempts - 1, 0), 60))


def process_outbox(now=None, limit=200):
    now = now or timezone.now()
    events = list(
        OutboxEvent.objects.filter(
            processed_at__isnull=True,
            next_attempt__lte=now,
            attempts__lt=OUTBOX_MAX_ATTEMPTS,
        ).order_by("id")[:limit]
    )
    processed = 0
    for event in events:
        try:
            with transaction.atomic():
                with acting(depth=event.depth + 1):
                    for handler in list(_subscribers):
                        handler(event)
                event.processed_at = timezone.now()
                event.save(update_fields=["processed_at"])
            processed += 1
        except Exception as error:
            event.attempts += 1
            event.last_error = str(error)[:255]
            event.next_attempt = now + backoff(event.attempts)
            event.save(update_fields=["attempts", "last_error", "next_attempt"])
            logger.warning("Outbox event %s failed: %s", event, error)
    return processed


def register_job(kind, handler):
    """``handler(job)`` returns a JSON-serialisable result or raises."""
    _job_handlers[kind] = handler


def schedule(kind, run_at, key, payload=None, max_attempts=5):
    """
    Schedule a job once. Scheduling again with the same ``key`` returns the
    existing job unchanged, so retried triggers cannot double-schedule.
    :return: (job, created)
    """
    return Job.objects.get_or_create(
        idempotency_key=key[:200],
        defaults={
            "kind": kind,
            "run_at": run_at,
            "payload": payload or {},
            "max_attempts": max_attempts,
        },
    )


def cancel(key):
    return Job.objects.filter(idempotency_key=key, status=Job.PENDING).update(
        status=Job.CANCELLED, finished=timezone.now()
    )


def recover_stale(now):
    """Jobs whose worker died mid-run become pending again."""
    return Job.objects.filter(status=Job.RUNNING, locked_until__lt=now).update(
        status=Job.PENDING
    )


def run_job(job, now):
    handler = _job_handlers.get(job.kind)
    if handler is None:
        job.status = Job.FAILED
        job.last_error = "No handler for job kind {}".format(job.kind)
        job.finished = now
        job.save(update_fields=["status", "last_error", "finished"])
        return False
    try:
        with transaction.atomic():
            result = handler(job)
            job.status = Job.DONE
            job.result = result if isinstance(result, dict) else {"result": result}
            job.finished = timezone.now()
            job.save(update_fields=["status", "result", "finished"])
        return True
    except Exception as error:
        job.refresh_from_db()
        job.last_error = str(error)[:255]
        if job.attempts >= job.max_attempts:
            job.status = Job.FAILED
            job.finished = now
        else:
            job.status = Job.PENDING
            job.run_at = now + backoff(job.attempts)
        job.save(update_fields=["status", "last_error", "finished", "run_at"])
        logger.warning("Job %s failed: %s", job, error)
        return False


def run_jobs(now=None, limit=100):
    now = now or timezone.now()
    recover_stale(now)
    done = 0
    for job_id in list(
        Job.objects.filter(status=Job.PENDING, run_at__lte=now)
        .order_by("run_at")
        .values_list("id", flat=True)[:limit]
    ):
        # Claim with a conditional update so two workers never run one job.
        claimed = Job.objects.filter(id=job_id, status=Job.PENDING).update(
            status=Job.RUNNING,
            locked_until=now + JOB_LOCK,
            attempts=F("attempts") + 1,
        )
        if not claimed:
            continue
        job = Job.objects.get(id=job_id)
        if run_job(job, now):
            done += 1
    return done


def prune(now=None):
    now = now or timezone.now()
    cutoff = now - RETENTION
    deleted, _ = OutboxEvent.objects.filter(processed_at__lt=cutoff).delete()
    jobs, _ = Job.objects.filter(
        status__in=[Job.DONE, Job.CANCELLED], finished__lt=cutoff
    ).delete()
    return deleted + jobs
