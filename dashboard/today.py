# -*- coding: utf-8 -*-
"""The Today screen and one-tap quick logging."""

import datetime

from django.contrib import messages
from django.core import signing
from django.db import transaction
from django.db.models import Sum
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.utils.translation import ngettext
from django.views import View
from django.views.generic import TemplateView

from babybuddy.mixins import LoginRequiredMixin
from core import models, timeline
from family.models import Preferences
from family.scope import scope_queryset, visible_children

from . import panels

UNDO_SALT = "littleyears.today.undo"
UNDO_WINDOW = datetime.timedelta(minutes=10)
SESSION_UNDO = "ly_undo"

#: Quick log actions: name -> (label, icon, category, permission)
QUICK_ACTIONS = {
    "diaper_wet": (
        gettext_lazy("Wet diaper"),
        "diaperchange",
        "diaper",
        "core.add_diaperchange",
    ),
    "diaper_solid": (
        gettext_lazy("Dirty diaper"),
        "diaperchange",
        "diaper",
        "core.add_diaperchange",
    ),
    "diaper_both": (
        gettext_lazy("Wet and dirty"),
        "diaperchange",
        "diaper",
        "core.add_diaperchange",
    ),
    "timer_sleep": (gettext_lazy("Start sleep"), "sleep", "sleep", "core.add_timer"),
    "timer_feeding": (
        gettext_lazy("Start feeding"),
        "feeding",
        "meal",
        "core.add_timer",
    ),
    "timer_tummytime": (
        gettext_lazy("Start tummy time"),
        "tummytime",
        "other",
        "core.add_timer",
    ),
}
DEFAULT_QUICK = ["diaper_wet", "diaper_solid", "timer_sleep", "timer_feeding"]

#: Forms reachable from "More": url name -> (label, icon, permission)
FORM_LINKS = [
    ("core:feeding-add", gettext_lazy("Feeding"), "feeding", "core.add_feeding"),
    (
        "core:bottle-feeding-add",
        gettext_lazy("Bottle feeding"),
        "feeding",
        "core.add_feeding",
    ),
    (
        "core:diaperchange-add",
        gettext_lazy("Diaper change"),
        "diaperchange",
        "core.add_diaperchange",
    ),
    ("core:sleep-add", gettext_lazy("Sleep"), "sleep", "core.add_sleep"),
    ("core:note-add", gettext_lazy("Note"), "note", "core.add_note"),
    (
        "core:medication-add",
        gettext_lazy("Medication"),
        "medication",
        "core.add_medication",
    ),
    (
        "core:temperature-add",
        gettext_lazy("Temperature"),
        "temperature",
        "core.add_temperature",
    ),
    (
        "core:tummytime-add",
        gettext_lazy("Tummy time"),
        "tummytime",
        "core.add_tummytime",
    ),
    ("core:pumping-add", gettext_lazy("Pumping"), "pumping", "core.add_pumping"),
    ("core:weight-add", gettext_lazy("Weight"), "weight", "core.add_weight"),
    ("core:height-add", gettext_lazy("Height"), "height", "core.add_height"),
]

#: Timer name -> the form that finishes it.
TIMER_TARGETS = {
    "sleep": ("core:sleep-add", gettext_lazy("Finish sleep")),
    "feeding": ("core:feeding-add", gettext_lazy("Finish feeding")),
    "tummy time": ("core:tummytime-add", gettext_lazy("Finish tummy time")),
}
TIMER_NAMES = {
    "timer_sleep": gettext_lazy("Sleep"),
    "timer_feeding": gettext_lazy("Feeding"),
    "timer_tummytime": gettext_lazy("Tummy time"),
}

BACKDATE_CHOICES = [0, 5, 10, 15, 30, 60]


def age_label(birth_date, today=None):
    """A short, human age: "3 weeks", "14 months", "4 years 2 months"."""
    today = today or timezone.localdate()
    days = (today - birth_date).days
    if days < 0:
        return _("not born yet")
    if days < 14:
        return ngettext("%(n)d day", "%(n)d days", days) % {"n": days}
    months = (today.year - birth_date.year) * 12 + (today.month - birth_date.month)
    if today.day < birth_date.day:
        months -= 1
    if months < 2:
        weeks = days // 7
        return ngettext("%(n)d week", "%(n)d weeks", weeks) % {"n": weeks}
    if months < 24:
        return ngettext("%(n)d month", "%(n)d months", months) % {"n": months}
    years, rest = divmod(months, 12)
    label = ngettext("%(n)d year", "%(n)d years", years) % {"n": years}
    if rest and years < 6:
        label += " " + ngettext("%(n)d month", "%(n)d months", rest) % {"n": rest}
    return label


def compact_duration(delta):
    """ "45m", "2h 16m", "3d 4h": short enough for a phone tile."""
    minutes = int(delta.total_seconds() // 60)
    if minutes < 1:
        return _("under a minute")
    days, minutes = divmod(minutes, 24 * 60)
    hours, minutes = divmod(minutes, 60)
    if days:
        return _("%(d)dd %(h)dh") % {"d": days, "h": hours}
    if hours:
        return _("%(h)dh %(m)dm") % {"h": hours, "m": minutes}
    return _("%(m)dm") % {"m": minutes}


def greeting(now=None):
    hour = timezone.localtime(now).hour
    if hour < 5:
        return _("Good night")
    if hour < 12:
        return _("Good morning")
    if hour < 18:
        return _("Good afternoon")
    return _("Good evening")


def day_bounds(day=None):
    day = day or timezone.localdate()
    start = timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))
    end = start + datetime.timedelta(days=1)
    return start, end


def sleep_total(child, start, end):
    """Total sleep overlapping [start, end), clipped to the window."""
    total = datetime.timedelta()
    count = 0
    for sleep in models.Sleep.objects.filter(child=child, start__lt=end, end__gt=start):
        total += min(sleep.end, end) - max(sleep.start, start)
        count += 1
    return total, count


def select_child(request):
    """The child to show: ?child=slug, the remembered one, or the first."""
    children = visible_children(request.user).order_by("last_name", "first_name", "id")
    prefs = Preferences.for_user(request.user)
    slug = request.GET.get("child")
    child = None
    if slug:
        child = children.filter(slug=slug).first()
        if child is None:
            raise Http404
    elif prefs.last_child_id:
        child = children.filter(pk=prefs.last_child_id).first()
    if child is None:
        child = children.first()
    if child is not None and prefs.last_child_id != child.pk:
        prefs.last_child = child
        prefs.save(update_fields=["last_child"])
    return child, children


def active_timers(user, child):
    timers = scope_queryset(models.Timer.objects.filter(active=True), user)
    timers = timers.filter(child=child) | timers.filter(child__isnull=True, user=user)
    result = []
    for timer in timers.select_related("user").order_by("start"):
        target = TIMER_TARGETS.get((timer.name or "").strip().lower())
        result.append({"timer": timer, "target": target})
    return result


def make_undo_token(instance, user):
    return signing.dumps(
        {"m": instance._meta.label_lower, "pk": instance.pk, "u": user.pk},
        salt=UNDO_SALT,
    )


class Today(LoginRequiredMixin, TemplateView):
    template_name = "dashboard/today.html"

    def get(self, request, *args, **kwargs):
        child, children = select_child(request)
        if child is None:
            return redirect("babybuddy:welcome")
        self.child = child
        self.children = children
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        request, user, child = self.request, self.request.user, self.child
        now = timezone.now()
        start, end = day_bounds()
        stats = []

        if user.has_perm("core.view_feeding"):
            last = models.Feeding.objects.filter(child=child).order_by("-end").first()
            stats.append(
                {
                    "label": _("Last feeding"),
                    "since": last.end if last else None,
                    "category": "meal",
                }
            )
            bottle = models.Feeding.objects.filter(
                child=child, start__gte=start, start__lt=end, amount__isnull=False
            ).aggregate(total=Sum("amount"))
            fed_count = models.Feeding.objects.filter(
                child=child, start__gte=start, start__lt=end
            ).count()
            stats.append(
                {
                    "label": _("Feedings today"),
                    "value": fed_count,
                    "detail": (
                        _("%(amount)s recorded amount")
                        % {"amount": round(bottle["total"], 1)}
                        if bottle["total"]
                        else ""
                    ),
                    "category": "meal",
                }
            )
        if user.has_perm("core.view_diaperchange"):
            last = (
                models.DiaperChange.objects.filter(child=child)
                .order_by("-time")
                .first()
            )
            stats.append(
                {
                    "label": _("Last diaper"),
                    "since": last.time if last else None,
                    "category": "diaper",
                }
            )
        if user.has_perm("core.view_sleep"):
            total, count = sleep_total(child, start, end)
            stats.append(
                {
                    "label": _("Sleep today"),
                    "duration": total if count else None,
                    "detail": (
                        ngettext("%(n)d sleep", "%(n)d sleeps", count) % {"n": count}
                        if count
                        else ""
                    ),
                    "category": "sleep",
                }
            )

        prefs = Preferences.for_user(user)
        quick = [
            {
                "action": name,
                "label": QUICK_ACTIONS[name][0],
                "icon": QUICK_ACTIONS[name][1],
                "category": QUICK_ACTIONS[name][2],
                "timer_name": TIMER_NAMES.get(name, ""),
            }
            for name in (prefs.quick_log or DEFAULT_QUICK)
            if name in QUICK_ACTIONS and user.has_perm(QUICK_ACTIONS[name][3])
        ]
        more = [
            {"url": reverse(url), "label": label, "icon": icon}
            for url, label, icon, perm in FORM_LINKS
            if user.has_perm(perm)
        ]

        recent = timeline.get_objects(timezone.localtime(start), child, user)[:6]

        undo = request.session.get(SESSION_UNDO)
        if undo and now.timestamp() - undo.get("at", 0) > UNDO_WINDOW.total_seconds():
            undo = None

        context.update(
            {
                "child": child,
                "children": self.children,
                "offline_children": [
                    {"id": c.pk, "name": c.first_name} for c in self.children
                ],
                "age": age_label(child.birth_date),
                "greeting": greeting(),
                "stats": stats,
                "timers": active_timers(user, child),
                "quick": quick,
                "more": more,
                "backdate_choices": BACKDATE_CHOICES,
                "recent": recent,
                "undo": undo,
                "panels": panels.render_panels(request, child),
                "now": now,
            }
        )
        return context


class QuickLog(LoginRequiredMixin, View):
    """Create a common entry in one tap. Always answers with a redirect."""

    def post(self, request):
        action = request.POST.get("action")
        if action not in QUICK_ACTIONS:
            return HttpResponseBadRequest()
        label, _icon, _category, perm = QUICK_ACTIONS[action]
        if not request.user.has_perm(perm):
            messages.error(request, _("You do not have permission to do that."))
            return redirect("dashboard:today")
        child = (
            visible_children(request.user).filter(pk=request.POST.get("child")).first()
        )
        if child is None:
            raise Http404
        try:
            minutes = int(request.POST.get("ago", 0))
        except (TypeError, ValueError):
            minutes = 0
        if minutes not in BACKDATE_CHOICES:
            minutes = 0
        when = timezone.now() - datetime.timedelta(minutes=minutes)

        with transaction.atomic():
            if action.startswith("diaper_"):
                instance = models.DiaperChange(
                    child=child,
                    time=when,
                    wet=action in ("diaper_wet", "diaper_both"),
                    solid=action in ("diaper_solid", "diaper_both"),
                )
            else:
                instance = models.Timer(
                    child=child,
                    name=str(TIMER_NAMES[action]),
                    start=when,
                    user=request.user,
                )
            instance.full_clean()
            instance.save()

        request.session[SESSION_UNDO] = {
            "token": make_undo_token(instance, request.user),
            "label": str(label),
            "at": timezone.now().timestamp(),
        }
        if minutes:
            messages.success(
                request,
                _("%(what)s logged for %(child)s, %(minutes)d minutes ago.")
                % {"what": label, "child": child.first_name, "minutes": minutes},
            )
        else:
            messages.success(
                request,
                _("%(what)s logged for %(child)s.")
                % {"what": label, "child": child.first_name},
            )
        return redirect("{}?child={}".format(reverse("dashboard:today"), child.slug))


class Undo(LoginRequiredMixin, View):
    """Undo the last quick log, within a short window, by the same user."""

    ALLOWED = {"core.diaperchange": models.DiaperChange, "core.timer": models.Timer}

    def post(self, request):
        try:
            data = signing.loads(
                request.POST.get("token", ""),
                salt=UNDO_SALT,
                max_age=UNDO_WINDOW.total_seconds(),
            )
        except signing.BadSignature:
            messages.error(request, _("That can no longer be undone."))
            return redirect("dashboard:today")
        model = self.ALLOWED.get(data.get("m"))
        if model is None or data.get("u") != request.user.pk:
            messages.error(request, _("That can no longer be undone."))
            return redirect("dashboard:today")
        instance = (
            scope_queryset(model.objects.all(), request.user)
            .filter(pk=data["pk"])
            .first()
        )
        request.session.pop(SESSION_UNDO, None)
        if instance is None:
            messages.info(request, _("That entry was already removed."))
        else:
            instance.delete()
            messages.success(request, _("Undone."))
        return redirect("dashboard:today")
