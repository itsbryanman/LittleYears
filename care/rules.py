# -*- coding: utf-8 -*-
"""
The automation engine: WHEN a trigger happens, IF conditions hold, WAIT a
while, THEN run actions.

Rules are data, validated against a small fixed vocabulary; there is no way
to run code, shell commands or arbitrary requests. Actions can only create
tasks, send reminders, open a routine checklist, prepare a handover draft or
announce an event to already configured webhooks and MQTT. No action touches
medication records or controls devices.

Reliability:

* every firing is keyed (rule + triggering event, or rule + scheduled local
  time) and stored, so a replayed event or a restart never fires twice;
* waits are durable jobs, so a restart does not lose a pending reminder;
* events caused by a rule carry a depth, and rules ignore events at or
  beyond ``MAX_DEPTH``, so rules cannot trigger each other forever;
* each rule fires at most ``MAX_RUNS_PER_HOUR`` times an hour;
* schedules use the household time zone; a time skipped by a daylight
  saving change fires at the first valid moment after it, a repeated hour
  fires once, and a schedule missed while the server was down fires late
  only within ``MISSED_GRACE``.
"""

import datetime
import re
import uuid
import zoneinfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from care.models import AutomationRule, CareRoutine, Handover, RuleRun, Task

VERSION = 1
MAX_DEPTH = 3
MAX_RUNS_PER_HOUR = 30
MAX_WAIT_MINUTES = 24 * 60
MISSED_GRACE = datetime.timedelta(hours=2)
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

#: Events a rule can start from: event type -> label.
EVENT_TRIGGERS = {
    "sleep.created": gettext_lazy("a sleep is logged"),
    "feeding.created": gettext_lazy("a feeding is logged"),
    "diaperchange.created": gettext_lazy("a diaper change is logged"),
    "tummytime.created": gettext_lazy("tummy time is logged"),
    "note.created": gettext_lazy("a note is added"),
    "timer.created": gettext_lazy("a timer starts"),
    "timer.deleted": gettext_lazy("a timer ends"),
    "tracker.created": gettext_lazy("a custom tracker entry is logged"),
    "task.completed": gettext_lazy("a task is completed"),
    "handover.created": gettext_lazy("a handover is shared"),
    "routine.completed": gettext_lazy("a routine checklist is completed"),
    "supplies.low": gettext_lazy("a supply falls below its threshold"),
}

#: Models whose most recent entry conditions can look at.
EVENT_MODELS = {
    "feeding": ("core", "Feeding", "end"),
    "diaperchange": ("core", "DiaperChange", "time"),
    "sleep": ("core", "Sleep", "end"),
    "note": ("core", "Note", "time"),
    "tummytime": ("core", "TummyTime", "end"),
}

CONDITION_TYPES = ("time_between", "weekday", "no_event_since", "event_since", "nap")
ACTION_TYPES = ("create_task", "notify", "open_routine", "draft_handover", "emit_event")
TASK_CATEGORIES = ("general", "shopping", "checklist")


def household_tz():
    return zoneinfo.ZoneInfo(settings.TIME_ZONE)


def _time(value, name):
    if not isinstance(value, str) or not TIME_RE.match(value):
        raise ValidationError(_("%(name)s must be a time like 07:30.") % {"name": name})
    return value


def _days(value):
    if value in (None, ""):
        return []
    if not isinstance(value, list) or any(d not in range(7) for d in value):
        raise ValidationError(_("Days must be numbers 0 (Monday) to 6 (Sunday)."))
    return sorted(set(value))


def _text(value, name, limit):
    value = str(value or "").strip()
    if not value or len(value) > limit:
        raise ValidationError(
            _("%(name)s is required and can be at most %(n)d characters.")
            % {"name": name, "n": limit}
        )
    return value


def _target(value):
    value = str(value or "everyone")
    if value in ("everyone", "actor", "assignees"):
        return value
    if value.startswith("user:") and value[5:].isdigit():
        return value
    raise ValidationError(_("Unknown recipient."))


def validate(definition):
    """Validate and normalise a rule definition. Raises ValidationError."""
    if not isinstance(definition, dict):
        raise ValidationError(_("A rule must be an object."))
    trigger = definition.get("trigger") or {}
    ttype = trigger.get("type")
    if ttype == "event":
        if trigger.get("event") not in EVENT_TRIGGERS:
            raise ValidationError(_("Choose what starts the rule."))
        trigger = {"type": "event", "event": trigger["event"]}
    elif ttype == "schedule":
        trigger = {
            "type": "schedule",
            "time": _time(trigger.get("time"), _("Time")),
            "days": _days(trigger.get("days")),
        }
    elif ttype == "manual":
        trigger = {"type": "manual"}
    else:
        raise ValidationError(_("Unknown trigger."))

    conditions = []
    for raw in definition.get("conditions") or []:
        ctype = raw.get("type")
        if ctype == "time_between":
            conditions.append(
                {
                    "type": ctype,
                    "start": _time(raw.get("start"), _("Start")),
                    "end": _time(raw.get("end"), _("End")),
                }
            )
        elif ctype == "weekday":
            days = _days(raw.get("days"))
            if not days:
                raise ValidationError(_("Choose at least one day."))
            conditions.append({"type": ctype, "days": days})
        elif ctype in ("no_event_since", "event_since"):
            if raw.get("event") not in EVENT_MODELS:
                raise ValidationError(_("Unknown activity in condition."))
            minutes = int(raw.get("minutes") or 0)
            if not 1 <= minutes <= 7 * 24 * 60:
                raise ValidationError(_("Minutes must be between 1 and 10080."))
            conditions.append(
                {"type": ctype, "event": raw["event"], "minutes": minutes}
            )
        elif ctype == "nap":
            conditions.append({"type": ctype, "nap": bool(raw.get("nap", True))})
        else:
            raise ValidationError(_("Unknown condition."))
    if len(conditions) > 5:
        raise ValidationError(_("A rule can have at most 5 conditions."))

    try:
        wait = int(definition.get("wait_minutes") or 0)
    except (TypeError, ValueError):
        raise ValidationError(_("Wait must be a number of minutes."))
    if not 0 <= wait <= MAX_WAIT_MINUTES:
        raise ValidationError(_("Wait can be at most 24 hours."))

    actions = []
    for raw in definition.get("actions") or []:
        atype = raw.get("type")
        if atype == "create_task":
            category = raw.get("category") or "general"
            if category not in TASK_CATEGORIES:
                raise ValidationError(_("Unknown task list."))
            due = int(raw.get("due_minutes") or 0)
            if not 0 <= due <= 7 * 24 * 60:
                raise ValidationError(_("Due time is out of range."))
            actions.append(
                {
                    "type": atype,
                    "title": _text(raw.get("title"), _("Task"), 200),
                    "category": category,
                    "assign": (
                        _target(raw.get("assign") or "nobody")
                        if raw.get("assign") not in (None, "", "nobody")
                        else "nobody"
                    ),
                    "due_minutes": due,
                    "once": bool(raw.get("once")),
                }
            )
        elif atype == "notify":
            actions.append(
                {
                    "type": atype,
                    "message": _text(raw.get("message"), _("Message"), 200),
                    "to": _target(raw.get("to")),
                }
            )
        elif atype == "open_routine":
            try:
                routine = int(raw.get("routine"))
            except (TypeError, ValueError):
                raise ValidationError(_("Choose a routine."))
            actions.append({"type": atype, "routine": routine})
        elif atype == "draft_handover":
            hours = int(raw.get("hours") or 8)
            if not 1 <= hours <= 48:
                raise ValidationError(_("A handover can cover 1 to 48 hours."))
            actions.append({"type": atype, "hours": hours})
        elif atype == "emit_event":
            name = str(raw.get("name") or "")
            if not re.match(r"^[a-z0-9][a-z0-9_-]{0,49}$", name):
                raise ValidationError(
                    _("Event names use lowercase letters, digits, - and _.")
                )
            actions.append({"type": atype, "name": name})
        else:
            raise ValidationError(_("Unknown action."))
    if not actions:
        raise ValidationError(_("A rule needs at least one action."))
    if len(actions) > 5:
        raise ValidationError(_("A rule can have at most 5 actions."))

    children = definition.get("children") or []
    if not isinstance(children, list) or any(not isinstance(c, int) for c in children):
        raise ValidationError(_("Children must be a list of ids."))
    return {
        "version": VERSION,
        "trigger": trigger,
        "children": sorted(set(children)),
        "conditions": conditions,
        "wait_minutes": wait,
        "actions": actions,
    }


# Descriptions -----------------------------------------------------------------

DAY_NAMES = [
    gettext_lazy("Mon"),
    gettext_lazy("Tue"),
    gettext_lazy("Wed"),
    gettext_lazy("Thu"),
    gettext_lazy("Fri"),
    gettext_lazy("Sat"),
    gettext_lazy("Sun"),
]


def _days_text(days):
    if not days or len(days) == 7:
        return _("every day")
    return ", ".join(str(DAY_NAMES[d]) for d in days)


def _target_text(target):
    if target == "everyone":
        return _("everyone")
    if target == "actor":
        return _("the person who logged it")
    if target == "assignees":
        return _("the assignee")
    if target.startswith("user:"):
        from django.contrib.auth import get_user_model

        user = get_user_model().objects.filter(pk=target[5:]).first()
        return user.get_username() if user else _("a removed user")
    return target


def describe(definition):
    """A plain-language sentence for a rule."""
    trigger = definition["trigger"]
    if trigger["type"] == "event":
        parts = [_("When %(what)s") % {"what": EVENT_TRIGGERS[trigger["event"]]}]
    elif trigger["type"] == "schedule":
        parts = [
            _("At %(time)s, %(days)s")
            % {"time": trigger["time"], "days": _days_text(trigger["days"])}
        ]
    else:
        parts = [_("When run by hand")]
    for c in definition["conditions"]:
        if c["type"] == "time_between":
            parts.append(
                _("if it is between %(a)s and %(b)s") % {"a": c["start"], "b": c["end"]}
            )
        elif c["type"] == "weekday":
            parts.append(_("if it is %(days)s") % {"days": _days_text(c["days"])})
        elif c["type"] == "no_event_since":
            parts.append(
                _("if there has been no %(event)s for %(m)d minutes")
                % {"event": c["event"], "m": c["minutes"]}
            )
        elif c["type"] == "event_since":
            parts.append(
                _("if there was a %(event)s in the last %(m)d minutes")
                % {"event": c["event"], "m": c["minutes"]}
            )
        elif c["type"] == "nap":
            parts.append(
                _("if the sleep was a nap")
                if c["nap"]
                else _("if the sleep was not a nap")
            )
    if definition["wait_minutes"]:
        parts.append(_("wait %(m)d minutes") % {"m": definition["wait_minutes"]})
    actions = []
    for a in definition["actions"]:
        if a["type"] == "create_task":
            actions.append(_("add the task “%(t)s”") % {"t": a["title"]})
        elif a["type"] == "notify":
            actions.append(
                _("remind %(who)s: “%(msg)s”")
                % {"who": _target_text(a["to"]), "msg": a["message"]}
            )
        elif a["type"] == "open_routine":
            routine = CareRoutine.objects.filter(pk=a["routine"]).first()
            actions.append(
                _("open the checklist “%(r)s”")
                % {"r": routine or _("(removed routine)")}
            )
        elif a["type"] == "draft_handover":
            actions.append(
                _("prepare a handover draft for the last %(h)d hours")
                % {"h": a["hours"]}
            )
        elif a["type"] == "emit_event":
            actions.append(_("announce the event “%(n)s”") % {"n": a["name"]})
    parts.append(_("then ") + _(" and ").join(actions))
    return ", ".join(parts) + "."


# Evaluation ---------------------------------------------------------------------


def _local(now):
    return timezone.localtime(now, household_tz())


def _hm(value):
    hours, minutes = value.split(":")
    return datetime.time(int(hours), int(minutes))


def _latest(event, child_id):
    from django.apps import apps

    app, model_name, field = EVENT_MODELS[event]
    model = apps.get_model(app, model_name)
    qs = model.objects.all()
    if child_id:
        qs = qs.filter(child_id=child_id)
    return qs.order_by("-" + field).values_list(field, flat=True).first()


def check_condition(condition, context, now):
    """:return: (ok, explanation)"""
    ctype = condition["type"]
    local = _local(now)
    if ctype == "time_between":
        start, end = _hm(condition["start"]), _hm(condition["end"])
        current = local.time()
        ok = (
            start <= current < end
            if start <= end
            else current >= start or current < end
        )
        return ok, _("Local time %(now)s is %(ok)s %(a)s–%(b)s.") % {
            "now": local.strftime("%H:%M"),
            "ok": _("within") if ok else _("outside"),
            "a": condition["start"],
            "b": condition["end"],
        }
    if ctype == "weekday":
        ok = local.weekday() in condition["days"]
        return ok, _("Today is %(day)s.") % {"day": DAY_NAMES[local.weekday()]}
    if ctype in ("no_event_since", "event_since"):
        last = _latest(condition["event"], context.get("child_id"))
        recent = last is not None and now - last <= datetime.timedelta(
            minutes=condition["minutes"]
        )
        ok = recent if ctype == "event_since" else not recent
        if last is None:
            detail = _("No %(event)s recorded.") % {"event": condition["event"]}
        else:
            minutes = int((now - last).total_seconds() // 60)
            detail = _("Last %(event)s was %(m)d minutes ago.") % {
                "event": condition["event"],
                "m": minutes,
            }
        return ok, detail
    if ctype == "nap":
        record = context.get("record")
        is_nap = bool(getattr(record, "nap", False))
        ok = is_nap == condition["nap"]
        return ok, (
            _("The sleep was a nap.") if is_nap else _("The sleep was not a nap.")
        )
    return False, _("Unknown condition.")  # pragma: no cover


def evaluate(definition, context, now):
    """:return: (all conditions met, explanation list)"""
    explanation = []
    children = definition.get("children") or []
    if children and context.get("child_id") not in children:
        explanation.append(
            {
                "ok": False,
                "text": _("The event is for a child this rule does not cover."),
            }
        )
        return False, explanation
    ok = True
    for condition in definition["conditions"]:
        passed, text = check_condition(condition, context, now)
        explanation.append({"ok": passed, "text": text})
        ok = ok and passed
    return ok, explanation


# Actions ------------------------------------------------------------------------


def _recipients(target, rule, context):
    from django.contrib.auth import get_user_model

    from family.scope import can_access_child

    User = get_user_model()
    if target == "actor":
        users = list(User.objects.filter(pk=context.get("actor_id"), is_active=True))
    elif target.startswith("user:"):
        users = list(User.objects.filter(pk=target[5:], is_active=True))
    elif target == "assignees":
        users = list(
            User.objects.filter(
                pk__in=[
                    t.assignee_id for t in context.get("tasks", []) if t.assignee_id
                ]
            )
        )
    else:
        users = list(User.objects.filter(is_active=True))
    child_id = context.get("child_id")
    # Never tell someone about a child they cannot see.
    return [
        u
        for u in users
        if (child_id is None or can_access_child(u, child_id))
        and (u.has_perm("care.view_task") or u.is_superuser)
    ]


def execute_actions(run, context, now):
    from care import notify

    results = []
    definition = run.rule.definition
    for index, action in enumerate(definition["actions"]):
        key = "{}:{}".format(run.pk, index)
        atype = action["type"]
        if atype == "create_task":
            dedupe = (
                "rule:{}:once:{}".format(run.rule_id, action["title"])
                if action["once"]
                else key
            )
            existing = Task.objects.filter(dedupe_key=dedupe, status=Task.OPEN).first()
            if existing is None and not action["once"]:
                existing = Task.objects.filter(dedupe_key=dedupe).first()
            if existing is not None:
                results.append(
                    {"action": index, "ok": True, "text": _("Task already exists.")}
                )
                context.setdefault("tasks", []).append(existing)
                continue
            assignee = None
            if action["assign"] != "nobody":
                people = _recipients(action["assign"], run.rule, context)
                assignee = people[0] if people else None
            task = Task.objects.create(
                title=action["title"],
                category=action["category"],
                child_id=context.get("child_id"),
                assignee=assignee,
                due=(
                    now + datetime.timedelta(minutes=action["due_minutes"])
                    if action["due_minutes"]
                    else None
                ),
                dedupe_key=dedupe,
                source="rule",
            )
            context.setdefault("tasks", []).append(task)
            results.append(
                {
                    "action": index,
                    "ok": True,
                    "text": _("Added task “%(t)s”.") % {"t": task.title},
                }
            )
        elif atype == "notify":
            people = _recipients(action["to"], run.rule, context)
            for user in people:
                notify.send(
                    user,
                    title=run.rule.name,
                    body=action["message"],
                    link=reverse("care:home"),
                    dedupe_key="{}:{}".format(key, user.pk),
                )
            results.append(
                {
                    "action": index,
                    "ok": True,
                    "text": _("Reminded %(n)d people.") % {"n": len(people)},
                }
            )
        elif atype == "open_routine":
            from care.routines import open_run

            routine = CareRoutine.objects.filter(
                pk=action["routine"], active=True
            ).first()
            if routine is None:
                results.append(
                    {
                        "action": index,
                        "ok": False,
                        "text": _("The routine no longer exists."),
                    }
                )
                continue
            open_run(routine, _local(now).date())
            results.append(
                {
                    "action": index,
                    "ok": True,
                    "text": _("Opened “%(r)s”.") % {"r": routine},
                }
            )
        elif atype == "draft_handover":
            from care.handovers import build_summary
            from core.models import Child

            # Drafts cover the whole household; health details are left out
            # because who will read the draft is not known yet.
            children = list(Child.objects.all())
            start = now - datetime.timedelta(hours=action["hours"])
            handover = Handover.objects.create(
                author=None,
                period_start=start,
                period_end=now,
                summary=build_summary(children, start, now, include_health=False),
                draft=True,
            )
            handover.children.set(children)
            results.append(
                {"action": index, "ok": True, "text": _("Prepared a handover draft.")}
            )
        elif atype == "emit_event":
            from events.tracking import emit

            emit(
                "rule.{}".format(action["name"]),
                child_id=context.get("child_id"),
                rule=run.rule_id,
                run=str(run.pk),
            )
            results.append(
                {
                    "action": index,
                    "ok": True,
                    "text": _("Announced “%(n)s”.") % {"n": action["name"]},
                }
            )
    return results


# Firing -------------------------------------------------------------------------


def _rate_limited(rule, now):
    recent = rule.runs.filter(
        created__gte=now - datetime.timedelta(hours=1),
        status__in=[RuleRun.DONE, RuleRun.WAITING],
    ).count()
    return recent >= MAX_RUNS_PER_HOUR


def fire(rule, trigger_key, context, now=None, depth=0, dry_run=False):
    """
    Evaluate and, unless ``dry_run``, act on one trigger of ``rule``.
    :return: the RuleRun, or None when this trigger was already handled
    """
    from events.dispatch import schedule

    now = now or timezone.now()
    definition = rule.definition
    explanation = [
        {
            "ok": True,
            "text": _("Triggered: %(key)s")
            % {"key": context.get("label", trigger_key)},
        }
    ]
    ok, checks = evaluate(definition, context, now)
    explanation += checks
    if ok and not dry_run and _rate_limited(rule, now):
        ok = False
        explanation.append(
            {
                "ok": False,
                "text": _(
                    "Skipped: this rule already ran %(n)d times in the last hour."
                )
                % {"n": MAX_RUNS_PER_HOUR},
            }
        )

    if dry_run:
        run = RuleRun(
            rule=rule,
            trigger_key="dry:{}".format(uuid.uuid4()),
            status=RuleRun.DRY_RUN,
            child_id=context.get("child_id"),
            explanation=explanation,
            results=(
                [
                    {
                        "action": i,
                        "ok": True,
                        "text": _("Would: %(what)s")
                        % {"what": a["type"].replace("_", " ")},
                    }
                    for i, a in enumerate(definition["actions"])
                ]
                if ok
                else []
            ),
            finished=now,
        )
        run.save()
        return run

    try:
        with transaction.atomic():
            run = RuleRun.objects.create(
                rule=rule,
                trigger_key=trigger_key[:200],
                status=RuleRun.WAITING if ok else RuleRun.SKIPPED,
                child_id=context.get("child_id"),
                explanation=explanation,
                depth=depth,
                finished=None if ok else now,
            )
    except IntegrityError:
        return None  # Already handled: a replayed event or a second worker.
    if not ok:
        return run
    wait = definition["wait_minutes"]
    if wait:
        run.explanation = explanation + [
            {
                "ok": True,
                "text": _("Waiting %(m)d minutes before acting.") % {"m": wait},
            }
        ]
        run.save(update_fields=["explanation"])
        schedule(
            "care.rule_actions",
            now + datetime.timedelta(minutes=wait),
            "rule-run:{}".format(run.pk),
            {"run": str(run.pk), "context": _serialisable(context)},
        )
        return run
    _complete(run, context, now)
    return run


def _serialisable(context):
    return {k: v for k, v in context.items() if k in ("child_id", "actor_id", "label")}


def _complete(run, context, now):
    from events.context import acting

    with acting(depth=run.depth + 1):
        run.results = execute_actions(run, context, now)
    run.status = RuleRun.DONE
    run.finished = now
    run.save(update_fields=["results", "status", "finished"])


def run_delayed(job):
    """Job handler: the WAIT of a rule is over."""
    run = RuleRun.objects.select_related("rule").filter(pk=job.payload["run"]).first()
    if run is None or run.status != RuleRun.WAITING:
        return {"skipped": True}
    now = timezone.now()
    if not run.rule.is_active(now):
        run.status = RuleRun.SKIPPED
        run.finished = now
        run.explanation = run.explanation + [
            {
                "ok": False,
                "text": _("The rule was paused or disabled before its actions ran."),
            }
        ]
        run.save(update_fields=["status", "finished", "explanation"])
        return {"skipped": True}
    _complete(run, dict(job.payload.get("context") or {}), now)
    return {"done": True}


def on_event(event):
    """Outbox subscriber: start event-triggered rules."""
    if event.depth >= MAX_DEPTH:
        return
    if event.type not in EVENT_TRIGGERS:
        return
    record = None
    rules = [
        r
        for r in AutomationRule.objects.filter(enabled=True)
        if r.is_active() and r.definition.get("trigger", {}).get("event") == event.type
    ]
    if not rules:
        return
    if event.type == "sleep.created":
        from core.models import Sleep

        record = Sleep.objects.filter(pk=event.payload.get("object_id")).first()
    context = {
        "child_id": event.child_id,
        "actor_id": event.payload.get("actor_id"),
        "record": record,
        "label": str(EVENT_TRIGGERS[event.type]),
    }
    for rule in rules:
        fire(rule, "event:{}".format(event.event_id), context, depth=event.depth)


def _first_valid_instant(wall, tz):
    """
    The UTC instant of a local wall time. A time skipped by a daylight saving
    change (it does not exist) moves to the first valid minute after the gap;
    a repeated time resolves to its first occurrence.
    """
    candidate = wall
    for _step in range(4 * 60):
        local = candidate.replace(tzinfo=tz, fold=0)
        instant = local.astimezone(datetime.timezone.utc)
        if instant.astimezone(tz).replace(tzinfo=None) == candidate:
            return instant
        candidate += datetime.timedelta(minutes=1)
    return wall.replace(tzinfo=tz).astimezone(datetime.timezone.utc)  # pragma: no cover


def scheduled_times(rule, start, end):
    """Local scheduled instants of ``rule`` in (start, end], as UTC datetimes."""
    trigger = rule.definition["trigger"]
    tz = household_tz()
    at = _hm(trigger["time"])
    local_start = start.astimezone(tz).date() - datetime.timedelta(days=1)
    local_end = end.astimezone(tz).date()
    day = local_start
    out = []
    while day <= local_end:
        if not trigger["days"] or day.weekday() in trigger["days"]:
            instant = _first_valid_instant(datetime.datetime.combine(day, at), tz)
            if start < instant <= end:
                out.append((day, instant))
        day += datetime.timedelta(days=1)
    return out


def process_schedules(now=None):
    """Worker task: fire schedule-triggered rules that are due."""
    now = now or timezone.now()
    fired = 0
    for rule in AutomationRule.objects.filter(enabled=True):
        if rule.definition.get("trigger", {}).get("type") != "schedule":
            continue
        since = rule.schedule_checked_until
        if since is None:
            # A new or edited rule starts from now; nothing is fired late.
            AutomationRule.objects.filter(pk=rule.pk).update(schedule_checked_until=now)
            continue
        for day, instant in scheduled_times(rule, since, now):
            key = "schedule:{}T{}".format(
                day.isoformat(), rule.definition["trigger"]["time"]
            )
            if not rule.is_active(instant):
                continue
            if now - instant > MISSED_GRACE:
                try:
                    with transaction.atomic():
                        RuleRun.objects.create(
                            rule=rule,
                            trigger_key=key,
                            status=RuleRun.SKIPPED,
                            explanation=[
                                {
                                    "ok": False,
                                    "text": _(
                                        "Missed while the server was not running."
                                    ),
                                }
                            ],
                            finished=now,
                        )
                except IntegrityError:
                    pass
                continue
            children = rule.definition.get("children") or [None]
            for child_id in children:
                context = {
                    "child_id": child_id,
                    "label": _("scheduled time %(t)s")
                    % {"t": rule.definition["trigger"]["time"]},
                }
                suffix = ":child:{}".format(child_id) if child_id else ""
                if fire(rule, key + suffix, context, now=now):
                    fired += 1
        AutomationRule.objects.filter(pk=rule.pk).update(schedule_checked_until=now)
    return fired


def run_manually(rule, user, child_id=None):
    context = {
        "child_id": child_id,
        "actor_id": user.pk,
        "label": _("run by %(u)s") % {"u": user.get_username()},
    }
    return fire(rule, "manual:{}".format(uuid.uuid4()), context)


def dry_run(rule, child_id=None, now=None):
    context = {"child_id": child_id, "label": _("dry run")}
    if rule.definition["trigger"].get("event") == "sleep.created":
        from core.models import Sleep

        qs = Sleep.objects.all()
        if child_id:
            qs = qs.filter(child_id=child_id)
        context["record"] = qs.order_by("-end").first()
    return fire(rule, "dry", context, now=now, dry_run=True)
