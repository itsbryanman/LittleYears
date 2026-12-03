# -*- coding: utf-8 -*-
"""Care sections on the Today screen."""

import datetime

from django.db.models import Q
from django.utils import timezone

from care import notify, routines
from care.models import Task


def handover_panel(request, child):
    from care.views import visible_handovers

    user = request.user
    context = {"unread": notify.unread_count(user)}
    if user.has_perm("care.view_handover"):
        since = timezone.now() - datetime.timedelta(hours=48)
        context["handover"] = (
            visible_handovers(user)
            .filter(
                draft=False,
                acknowledged_at__isnull=True,
                created__gte=since,
                children=child,
            )
            .exclude(author=user)
            .first()
        )
        if user.has_perm("care.change_handover"):
            context["draft"] = (
                visible_handovers(user).filter(draft=True, created__gte=since).first()
            )
    if not any(context.values()):
        return None
    return {"template": "care/panel_handover.html", "context": context}


def upcoming_panel(request, child):
    user = request.user
    context = {"child": child}
    if user.has_perm("care.view_careroutine"):
        from care.views import visible_routines

        qs = (
            visible_routines(user)
            .filter(active=True)
            .filter(Q(child__isnull=True) | Q(child=child))
        )
        context["routines"] = routines.due_today(routines=qs)
    if user.has_perm("care.view_task"):
        from care.views import visible_tasks

        end_of_day = timezone.localtime().replace(hour=23, minute=59, second=59)
        context["tasks"] = list(
            visible_tasks(user)
            .filter(status=Task.OPEN)
            .filter(Q(child__isnull=True) | Q(child=child))
            .filter(Q(due__lte=end_of_day) | Q(assignee=user))
            .exclude(category="shopping")[:5]
        )
    if not context.get("routines") and not context.get("tasks"):
        return None
    context["can_check"] = user.has_perm("care.check_careroutine")
    context["can_complete"] = user.has_perm("care.change_task")
    return {"template": "care/panel_upcoming.html", "context": context}
