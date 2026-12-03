# -*- coding: utf-8 -*-
"""Custom tracker entries in History and on Today."""

import datetime

from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from family.scope import scope_queryset
from trackers.models import TrackerDefinition, TrackerEntry


def history_source(day_start, child, user):
    if not user.has_perm("trackers.view_trackerentry"):
        return []
    entries = scope_queryset(
        TrackerEntry.objects.filter(
            time__gte=day_start, time__lt=day_start + datetime.timedelta(days=1)
        ).select_related("definition", "revision", "child"),
        user,
    )
    if child is not None:
        entries = entries.filter(child=child)
    events = []
    for entry in entries:
        events.append(
            {
                "time": timezone.localtime(entry.time),
                "event": "{}: {}".format(entry.child.first_name, entry.definition.name),
                "details": [entry.summary()] if entry.values else [],
                "edit_link": reverse("trackers:entry-update", args=[entry.pk]),
                "model_name": "tracker:" + entry.definition.slug,
                "model_label": "trackers.trackerentry",
                "pk": str(entry.pk),
                "child_id": entry.child_id,
            }
        )
    return events


def history_categories(user):
    if not user.has_perm("trackers.view_trackerentry"):
        return []
    from trackers.views import visible_definitions

    return [
        ("tracker:" + d.slug, d.name)
        for d in visible_definitions(user).order_by("name")
    ]


def today_panel(request, child):
    user = request.user
    if not user.has_perm("trackers.add_trackerentry"):
        return None
    from trackers.views import visible_definitions

    definitions = [
        d
        for d in visible_definitions(user).filter(quick_log=True, archived=False)
        if d.available_for(child)
    ]
    if not definitions:
        return None
    return {
        "template": "trackers/today_panel.html",
        "context": {"definitions": definitions, "child": child, "title": _("Trackers")},
    }
