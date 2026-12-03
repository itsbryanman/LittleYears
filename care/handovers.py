# -*- coding: utf-8 -*-
"""
Handover summaries: what happened during a shift, for the next caregiver.

A summary is built from stored records only and saved as JSON with the
handover, so it reads the same later even if records are edited. Health
details (temperature, medication, health trackers) are included only when
the author may see them and asked for them; a summary shown to someone
without health access leaves them out again.
"""

import datetime

from django.db.models import Q
from django.utils import timezone

from care.models import Task
from core import models as core


def _iso(value):
    return value.isoformat() if value else None


def _sleep_minutes(child, start, end):
    total = datetime.timedelta()
    for sleep in core.Sleep.objects.filter(child=child, start__lt=end, end__gt=start):
        total += min(sleep.end, end) - max(sleep.start, start)
    return int(total.total_seconds() // 60)


def build_summary(children, start, end, include_health=False):
    summary = {"generated": _iso(timezone.now()), "children": [], "tasks": []}
    for child in children:
        last_feeding = (
            core.Feeding.objects.filter(child=child, end__lte=end)
            .order_by("-end")
            .first()
        )
        last_diaper = (
            core.DiaperChange.objects.filter(child=child, time__lte=end)
            .order_by("-time")
            .first()
        )
        timers = core.Timer.objects.filter(child=child, active=True).order_by("start")
        entry = {
            "id": child.pk,
            "name": child.first_name,
            "last_feeding": _iso(last_feeding.end) if last_feeding else None,
            "last_feeding_type": (
                last_feeding.get_type_display() if last_feeding else ""
            ),
            "last_diaper": _iso(last_diaper.time) if last_diaper else None,
            "feedings": core.Feeding.objects.filter(
                child=child, start__gte=start, start__lt=end
            ).count(),
            "diapers": core.DiaperChange.objects.filter(
                child=child, time__gte=start, time__lt=end
            ).count(),
            "sleep_minutes": _sleep_minutes(child, start, end),
            "timers": [{"name": str(t), "start": _iso(t.start)} for t in timers],
            "notes": [
                n.note[:300]
                for n in core.Note.objects.filter(
                    child=child, time__gte=start, time__lt=end
                ).order_by("time")[:10]
            ],
        }
        if include_health:
            entry["temperatures"] = [
                {"time": _iso(t.time), "value": t.temperature}
                for t in core.Temperature.objects.filter(
                    child=child, time__gte=start, time__lt=end
                ).order_by("time")
            ]
            entry["medication"] = [
                {
                    "time": _iso(m.time),
                    "name": m.name,
                    "dosage": m.dosage,
                    "unit": m.dosage_unit,
                }
                for m in core.Medication.objects.filter(
                    child=child, time__gte=start, time__lt=end
                ).order_by("time")
            ]
            from trackers.models import TrackerEntry

            entry["symptoms"] = [
                {
                    "time": _iso(e.time),
                    "tracker": e.definition.name,
                    "summary": e.summary(),
                }
                for e in TrackerEntry.objects.filter(
                    child=child,
                    time__gte=start,
                    time__lt=end,
                    definition__category="health",
                ).select_related("definition", "revision")[:20]
            ]
        summary["children"].append(entry)
    child_ids = [c.pk for c in children]
    for task in (
        Task.objects.filter(status=Task.OPEN)
        .filter(Q(child__isnull=True) | Q(child_id__in=child_ids))
        .order_by("due")[:20]
    ):
        summary["tasks"].append(
            {"title": task.title, "due": _iso(task.due), "child": task.child_id}
        )
    return summary


def for_viewer(summary, user):
    """A copy of a stored summary with what ``user`` may not see removed."""
    from family.scope import can_access_child

    health = user.has_perm("core.view_medication") or user.is_superuser
    children = []
    for entry in summary.get("children", []):
        if not can_access_child(user, entry.get("id")):
            continue
        entry = dict(entry)
        if not health:
            for key in ("temperatures", "medication", "symptoms"):
                entry.pop(key, None)
        children.append(entry)
    tasks = [
        t
        for t in summary.get("tasks", [])
        if t.get("child") is None or can_access_child(user, t["child"])
    ]
    return dict(summary, children=children, tasks=tasks)


def default_period(user, now=None):
    """From the end of this user's last handover (or 8 hours ago) until now."""
    from care.models import Handover

    now = now or timezone.now()
    last = (
        Handover.objects.filter(author=user, draft=False)
        .order_by("-period_end")
        .first()
    )
    start = last.period_end if last else now - datetime.timedelta(hours=8)
    if now - start > datetime.timedelta(hours=48):
        start = now - datetime.timedelta(hours=48)
    return start, now
