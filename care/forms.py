# -*- coding: utf-8 -*-
import datetime

from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from care import rules
from care.models import WEEKDAYS, AutomationRule, CareRoutine, Task
from family.scope import visible_children


def _child_choices(user):
    return visible_children(user)


class TaskForm(forms.ModelForm):
    class Meta:
        model = Task
        fields = ["title", "category", "child", "assignee", "due", "notes"]
        widgets = {
            "due": forms.DateTimeInput(attrs={"type": "datetime-local"}),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["child"].queryset = _child_choices(user)
        self.fields["child"].label_from_instance = lambda c: c.name()
        self.fields["assignee"].queryset = (
            get_user_model().objects.filter(is_active=True).order_by("username")
        )
        self.fields["assignee"].label_from_instance = (
            lambda u: u.get_full_name() or u.get_username()
        )


class RoutineForm(forms.ModelForm):
    days = forms.TypedMultipleChoiceField(
        choices=WEEKDAYS,
        coerce=int,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label=_("Days"),
        help_text=_("Leave empty for every day."),
    )
    steps = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 6}),
        label=_("Checklist"),
        help_text=_("One step per line."),
        max_length=4000,
    )

    class Meta:
        model = CareRoutine
        fields = ["name", "child", "time", "days", "active"]
        widgets = {"time": forms.TimeInput(attrs={"type": "time"})}

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["child"].queryset = _child_choices(user)
        self.fields["child"].label_from_instance = lambda c: c.name()
        if self.instance.pk:
            self.initial["steps"] = "\n".join(s.text for s in self.instance.steps.all())

    def clean_steps(self):
        steps = [
            line.strip()
            for line in self.cleaned_data["steps"].splitlines()
            if line.strip()
        ]
        if not steps:
            raise ValidationError(_("Add at least one step."))
        if len(steps) > 30:
            raise ValidationError(_("A checklist can have at most 30 steps."))
        if any(len(s) > 200 for s in steps):
            raise ValidationError(_("Steps can be at most 200 characters."))
        return steps


EVENT_CHOICES = [(key, label) for key, label in rules.EVENT_TRIGGERS.items()]
ACTIVITY_CHOICES = [
    ("feeding", _("feeding")),
    ("diaperchange", _("diaper change")),
    ("sleep", _("sleep")),
    ("note", _("note")),
    ("tummytime", _("tummy time")),
]


class RuleForm(forms.Form):
    name = forms.CharField(max_length=100, label=_("Name"))
    trigger_type = forms.ChoiceField(
        choices=[
            ("event", _("Something is logged")),
            ("schedule", _("A time of day")),
            ("manual", _("Only when I run it")),
        ],
        label=_("When"),
    )
    event = forms.ChoiceField(
        choices=EVENT_CHOICES, required=False, label=_("What happens")
    )
    time = forms.CharField(
        required=False, label=_("Time"), widget=forms.TimeInput(attrs={"type": "time"})
    )
    days = forms.TypedMultipleChoiceField(
        choices=WEEKDAYS,
        coerce=int,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label=_("On"),
        help_text=_("Leave empty for every day."),
    )
    children = forms.ModelMultipleChoiceField(
        queryset=None,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label=_("For"),
        help_text=_("Leave empty for every child."),
    )
    wait_minutes = forms.IntegerField(
        min_value=0,
        max_value=rules.MAX_WAIT_MINUTES,
        initial=0,
        label=_("Wait (minutes)"),
        help_text=_("How long to wait before acting. 0 acts at once."),
    )

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["children"].queryset = _child_choices(user)
        self.fields["children"].label_from_instance = lambda c: c.name()


class ConditionForm(forms.Form):
    type = forms.ChoiceField(
        choices=[
            ("", _("—")),
            ("time_between", _("It is between two times")),
            ("weekday", _("It is one of these days")),
            ("no_event_since", _("Nothing logged for a while")),
            ("event_since", _("Something logged recently")),
            ("nap", _("The sleep was a nap")),
        ],
        required=False,
        label=_("If"),
    )
    start = forms.CharField(
        required=False, label=_("From"), widget=forms.TimeInput(attrs={"type": "time"})
    )
    end = forms.CharField(
        required=False, label=_("To"), widget=forms.TimeInput(attrs={"type": "time"})
    )
    days = forms.TypedMultipleChoiceField(
        choices=WEEKDAYS,
        coerce=int,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label=_("Days"),
    )
    event = forms.ChoiceField(
        choices=ACTIVITY_CHOICES, required=False, label=_("Activity")
    )
    minutes = forms.IntegerField(
        required=False, min_value=1, max_value=10080, label=_("Minutes")
    )

    def to_condition(self):
        data = self.cleaned_data
        ctype = data.get("type")
        if not ctype:
            return None
        if ctype == "time_between":
            return {"type": ctype, "start": data.get("start"), "end": data.get("end")}
        if ctype == "weekday":
            return {"type": ctype, "days": data.get("days") or []}
        if ctype in ("no_event_since", "event_since"):
            return {
                "type": ctype,
                "event": data.get("event"),
                "minutes": data.get("minutes"),
            }
        return {"type": "nap", "nap": True}


class ActionForm(forms.Form):
    type = forms.ChoiceField(
        choices=[
            ("", _("—")),
            ("notify", _("Send a reminder")),
            ("create_task", _("Add a task")),
            ("open_routine", _("Open a routine checklist")),
            ("draft_handover", _("Prepare a handover draft")),
            ("emit_event", _("Announce an event (webhooks, MQTT)")),
        ],
        required=False,
        label=_("Then"),
    )
    message = forms.CharField(required=False, max_length=200, label=_("Reminder text"))
    to = forms.ChoiceField(required=False, label=_("Remind"))
    title = forms.CharField(required=False, max_length=200, label=_("Task"))
    category = forms.ChoiceField(
        required=False,
        choices=[
            ("general", _("Tasks")),
            ("shopping", _("Shopping list")),
            ("checklist", _("Checklist")),
        ],
        label=_("List"),
    )
    assign = forms.ChoiceField(required=False, label=_("Assign to"))
    due_minutes = forms.IntegerField(
        required=False, min_value=0, max_value=10080, label=_("Due in (minutes)")
    )
    once = forms.BooleanField(
        required=False, label=_("Only if not already on the list")
    )
    routine = forms.ModelChoiceField(
        queryset=CareRoutine.objects.none(), required=False, label=_("Routine")
    )
    hours = forms.IntegerField(
        required=False,
        min_value=1,
        max_value=48,
        initial=8,
        label=_("Covering (hours)"),
    )
    name = forms.SlugField(required=False, max_length=50, label=_("Event name"))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        people = [("everyone", _("Everyone")), ("actor", _("Whoever logged it"))] + [
            ("user:{}".format(u.pk), u.get_full_name() or u.get_username())
            for u in get_user_model()
            .objects.filter(is_active=True)
            .order_by("username")
        ]
        self.fields["to"].choices = people
        self.fields["assign"].choices = [("nobody", _("Nobody"))] + people[1:]
        self.fields["routine"].queryset = CareRoutine.objects.filter(active=True)

    def to_action(self):
        data = self.cleaned_data
        atype = data.get("type")
        if not atype:
            return None
        if atype == "notify":
            return {
                "type": atype,
                "message": data.get("message"),
                "to": data.get("to") or "everyone",
            }
        if atype == "create_task":
            return {
                "type": atype,
                "title": data.get("title"),
                "category": data.get("category") or "general",
                "assign": data.get("assign") or "nobody",
                "due_minutes": data.get("due_minutes") or 0,
                "once": data.get("once", False),
            }
        if atype == "open_routine":
            return {
                "type": atype,
                "routine": data["routine"].pk if data.get("routine") else None,
            }
        if atype == "draft_handover":
            return {"type": atype, "hours": data.get("hours") or 8}
        return {"type": atype, "name": data.get("name")}


ConditionFormSet = forms.formset_factory(
    ConditionForm, extra=0, max_num=5, absolute_max=5
)
ActionFormSet = forms.formset_factory(ActionForm, extra=0, max_num=5, absolute_max=5)


def definition_from_forms(form, conditions, actions):
    data = form.cleaned_data
    trigger = {"type": data["trigger_type"]}
    if trigger["type"] == "event":
        trigger["event"] = data.get("event")
    elif trigger["type"] == "schedule":
        trigger["time"] = data.get("time")
        trigger["days"] = data.get("days") or []
    return rules.validate(
        {
            "trigger": trigger,
            "children": [c.pk for c in data.get("children") or []],
            "conditions": [c for c in (f.to_condition() for f in conditions) if c],
            "wait_minutes": data.get("wait_minutes") or 0,
            "actions": [a for a in (f.to_action() for f in actions) if a],
        }
    )


def initial_from_definition(rule):
    definition = rule.definition
    trigger = definition["trigger"]
    initial = {
        "name": rule.name,
        "trigger_type": trigger["type"],
        "event": trigger.get("event"),
        "time": trigger.get("time"),
        "days": trigger.get("days", []),
        "children": definition.get("children", []),
        "wait_minutes": definition.get("wait_minutes", 0),
    }
    conditions = [dict(c) for c in definition.get("conditions", [])]
    actions = []
    for a in definition.get("actions", []):
        a = dict(a)
        actions.append(a)
    return initial, conditions, actions


PRESETS = {
    "snack-after-nap": {
        "name": _("Snack after nap"),
        "definition": {
            "trigger": {"type": "event", "event": "sleep.created"},
            "conditions": [{"type": "nap", "nap": True}],
            "wait_minutes": 30,
            "actions": [
                {"type": "notify", "message": _("Time for a snack."), "to": "everyone"}
            ],
        },
    },
    "bedtime-checklist": {
        "name": _("Bedtime checklist reminder"),
        "definition": {
            "trigger": {"type": "schedule", "time": "19:00", "days": []},
            "conditions": [],
            "wait_minutes": 0,
            "actions": [
                {
                    "type": "notify",
                    "message": _("Bedtime routine is starting."),
                    "to": "everyone",
                }
            ],
        },
    },
    "no-feeding": {
        "name": _("Feeding check"),
        "definition": {
            "trigger": {"type": "schedule", "time": "12:00", "days": []},
            "conditions": [
                {"type": "no_event_since", "event": "feeding", "minutes": 240}
            ],
            "wait_minutes": 0,
            "actions": [
                {
                    "type": "notify",
                    "message": _("No feeding logged in the last 4 hours."),
                    "to": "everyone",
                }
            ],
        },
    },
    "shift-handover": {
        "name": _("End of shift handover"),
        "definition": {
            "trigger": {"type": "schedule", "time": "18:00", "days": [0, 1, 2, 3, 4]},
            "conditions": [],
            "wait_minutes": 0,
            "actions": [
                {"type": "draft_handover", "hours": 10},
                {
                    "type": "notify",
                    "message": _("A handover draft is ready to review."),
                    "to": "everyone",
                },
            ],
        },
    },
}


def preset_rule(key):
    preset = PRESETS.get(key)
    if preset is None:
        return None
    definition = {k: v for k, v in preset["definition"].items()}
    definition["actions"] = [
        {k: str(v) if k == "message" else v for k, v in a.items()}
        for a in definition["actions"]
    ]
    return AutomationRule(
        name=str(preset["name"]), definition=rules.validate(definition)
    )


def default_due():
    return timezone.localtime() + datetime.timedelta(hours=1)
