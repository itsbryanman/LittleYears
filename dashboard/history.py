# -*- coding: utf-8 -*-
"""
The History screen: one day of events, filterable by child, category and
the caregiver who recorded them.

Sources other than Baby Buddy's timeline (custom trackers, memories) are
added with :func:`register_source`. A source returns event dicts in the
timeline format: ``time``, ``event`` or ``details``, ``edit_link``,
``model_name`` and, for provenance, ``model_label`` and ``pk``.
"""

import datetime

from django.contrib.auth import get_user_model
from django.http import Http404
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.generic import TemplateView

from babybuddy.mixins import LoginRequiredMixin
from core import timeline
from events.models import ChangeRecord
from family.scope import child_ids, visible_children

CATEGORIES = {
    "diaperchange": gettext_lazy("Diapers"),
    "feeding": gettext_lazy("Feedings"),
    "sleep": gettext_lazy("Sleep"),
    "tummytime": gettext_lazy("Tummy time"),
    "note": gettext_lazy("Notes"),
    "medication": gettext_lazy("Medication"),
    "temperature": gettext_lazy("Temperature"),
}

_sources = []
_dynamic_categories = []


def register_source(func, categories=None, dynamic_categories=None):
    """
    :param func: ``func(day_start, child, user)`` returning event dicts
    :param categories: dict of model_name -> label this source produces
    :param dynamic_categories: ``func(user)`` returning [(model_name, label)]
        for categories that depend on stored data, e.g. custom trackers
    """
    _sources.append(func)
    if categories:
        CATEGORIES.update(categories)
    if dynamic_categories:
        _dynamic_categories.append(dynamic_categories)


def categories_for(user):
    items = [
        (key, label)
        for key, label in CATEGORIES.items()
        if key not in ("medication", "temperature")
        or user.has_perm("core.view_{}".format(key))
    ]
    for func in _dynamic_categories:
        items.extend(func(user))
    return items


def _core_source(day_start, child, user):
    events = timeline.get_objects(day_start, child, user)
    for event in events:
        event.setdefault("model_label", "core.{}".format(event["model_name"]))
    return events


register_source(_core_source)


def collect(day_start, child, user):
    events = []
    for source in _sources:
        events.extend(source(day_start, child, user))
    events.sort(key=lambda e: e["time"], reverse=True)
    return events


def attach_provenance(events):
    """Add ``recorded_at``, ``recorded_by`` and ``source`` from the change log."""
    keys = {(e.get("model_label"), str(e.get("pk"))) for e in events if e.get("pk")}
    if not keys:
        return events
    labels = {k[0] for k in keys}
    ids = {k[1] for k in keys}
    first = {}
    for record in (
        ChangeRecord.objects.filter(
            op=ChangeRecord.OP_CREATE, model__in=labels, object_id__in=ids
        )
        .select_related("actor")
        .order_by("id")
    ):
        first.setdefault((record.model, record.object_id), record)
    for event in events:
        record = first.get((event.get("model_label"), str(event.get("pk"))))
        if record is not None:
            event["recorded_at"] = timezone.localtime(record.at)
            event["recorded_by"] = record.actor
            event["recorded_source"] = record.get_source_display()
            # Only worth showing when it differs noticeably from event time.
            event["recorded_later"] = abs(
                record.at - event["time"]
            ) > datetime.timedelta(minutes=5)
    return events


class History(LoginRequiredMixin, TemplateView):
    template_name = "dashboard/history.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        request, user = self.request, self.request.user
        children = visible_children(user).order_by("last_name", "first_name", "id")

        child = None
        slug = request.GET.get("child")
        if slug:
            child = children.filter(slug=slug).first()
            if child is None:
                raise Http404

        try:
            day = datetime.date.fromisoformat(request.GET.get("date", ""))
        except ValueError:
            day = timezone.localdate()
        today = timezone.localdate()
        day = min(day, today)
        day_start = timezone.make_aware(
            datetime.datetime.combine(day, datetime.time.min)
        )

        categories = categories_for(user)
        allowed = {key for key, _label in categories}
        selected = [c for c in request.GET.getlist("category") if c in allowed]
        caregiver = request.GET.get("caregiver") or ""

        events = attach_provenance(collect(day_start, child, user))
        for event in events:
            label = event.get("model_label") or ""
            app_label, _sep, model = label.partition(".")
            event["can_edit"] = bool(event.get("edit_link")) and user.has_perm(
                "{}.change_{}".format(app_label, model)
            )
        if selected:
            events = [e for e in events if e.get("model_name") in selected]
        if caregiver:
            events = [
                e
                for e in events
                if e.get("recorded_by") and str(e["recorded_by"].pk) == caregiver
            ]

        records = ChangeRecord.objects.filter(actor__isnull=False)
        scope_ids = child_ids(user)
        if scope_ids is not None:
            records = records.filter(child_id__in=scope_ids)
        actor_ids = records.values_list("actor_id", flat=True).distinct()
        caregivers = (
            get_user_model().objects.filter(pk__in=actor_ids).order_by("username")
        )

        context.update(
            {
                "children": children,
                "child": child,
                "day": day,
                "previous_day": day - datetime.timedelta(days=1),
                "next_day": day + datetime.timedelta(days=1) if day < today else None,
                "is_today": day == today,
                "events": events,
                "categories": categories,
                "selected_categories": selected,
                "caregivers": caregivers,
                "caregiver": caregiver,
                "title": _("History"),
            }
        )
        return context
