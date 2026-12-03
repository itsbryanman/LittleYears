# -*- coding: utf-8 -*-
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

User = settings.AUTH_USER_MODEL

WEEKDAYS = [
    (0, _("Monday")),
    (1, _("Tuesday")),
    (2, _("Wednesday")),
    (3, _("Thursday")),
    (4, _("Friday")),
    (5, _("Saturday")),
    (6, _("Sunday")),
]


class Task(models.Model):
    OPEN, DONE, CANCELLED = "open", "done", "cancelled"
    model_name = "task"

    title = models.CharField(max_length=200, verbose_name=_("Task"))
    notes = models.TextField(blank=True, max_length=2000, verbose_name=_("Notes"))
    category = models.CharField(
        max_length=20,
        choices=[
            ("general", _("General")),
            ("shopping", _("Shopping list")),
            ("checklist", _("Checklist")),
            ("review", _("Needs review")),
        ],
        default="general",
        verbose_name=_("List"),
    )
    child = models.ForeignKey(
        "core.Child",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="tasks",
        verbose_name=_("Child"),
    )
    assignee = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_tasks",
        verbose_name=_("Assigned to"),
    )
    due = models.DateTimeField(null=True, blank=True, verbose_name=_("Due"))
    status = models.CharField(
        max_length=10,
        choices=[(OPEN, _("Open")), (DONE, _("Done")), (CANCELLED, _("Cancelled"))],
        default=OPEN,
        db_index=True,
    )
    completed_at = models.DateTimeField(null=True, blank=True)
    completed_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    #: Tasks created with the same key while one is still open are not
    #: created again ("add diapers to the shopping list once").
    dedupe_key = models.CharField(max_length=200, blank=True, db_index=True)
    source = models.CharField(max_length=20, default="manual")
    created = models.DateTimeField(default=timezone.now)
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        default_permissions = ("view", "add", "change", "delete")
        ordering = ["status", "due", "-created"]
        verbose_name = _("Task")
        verbose_name_plural = _("Tasks")

    def __str__(self):
        return self.title

    @property
    def overdue(self):
        return self.status == self.OPEN and self.due and self.due < timezone.now()


class CareRoutine(models.Model):
    """A checklist that opens at a set time on chosen days."""

    name = models.CharField(max_length=100, verbose_name=_("Name"))
    child = models.ForeignKey(
        "core.Child",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="routines",
        verbose_name=_("Child"),
        help_text=_("Leave empty for a household routine."),
    )
    time = models.TimeField(verbose_name=_("Time"))
    days = models.JSONField(
        default=list,
        blank=True,
        verbose_name=_("Days"),
        help_text=_("Leave empty for every day."),
    )
    active = models.BooleanField(default=True, verbose_name=_("Active"))
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ("view", "add", "change", "delete")
        ordering = ["time", "name"]
        permissions = [("check_careroutine", _("Can tick off routine steps"))]
        verbose_name = _("Routine")
        verbose_name_plural = _("Routines")

    def __str__(self):
        return self.name

    def runs_on(self, day):
        return not self.days or day.weekday() in self.days


class RoutineStep(models.Model):
    routine = models.ForeignKey(
        CareRoutine, on_delete=models.CASCADE, related_name="steps"
    )
    position = models.PositiveSmallIntegerField(default=0)
    text = models.CharField(max_length=200)

    class Meta:
        default_permissions = ()
        ordering = ["position", "id"]

    def __str__(self):
        return self.text


class RoutineRun(models.Model):
    """One day's checklist of a routine."""

    routine = models.ForeignKey(
        CareRoutine, on_delete=models.CASCADE, related_name="runs"
    )
    date = models.DateField()
    checked = models.JSONField(default=dict, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    completed_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=["routine", "date"], name="unique_routine_run"
            )
        ]

    @property
    def done(self):
        return self.completed_at is not None


class AutomationRule(models.Model):
    name = models.CharField(max_length=100, verbose_name=_("Name"))
    enabled = models.BooleanField(default=True, verbose_name=_("Enabled"))
    paused_until = models.DateTimeField(
        null=True, blank=True, verbose_name=_("Paused until")
    )
    definition = models.JSONField(verbose_name=_("Definition"))
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)
    #: For scheduled rules: the last local minute already considered.
    schedule_checked_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        default_permissions = ("view", "add", "change", "delete")
        ordering = ["name"]
        verbose_name = _("Automation")
        verbose_name_plural = _("Automations")

    def __str__(self):
        return self.name

    def is_active(self, now=None):
        now = now or timezone.now()
        return self.enabled and (self.paused_until is None or self.paused_until <= now)


class RuleRun(models.Model):
    WAITING, DONE, SKIPPED, FAILED, DRY_RUN = (
        "waiting",
        "done",
        "skipped",
        "failed",
        "dry_run",
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    rule = models.ForeignKey(
        AutomationRule, on_delete=models.CASCADE, related_name="runs"
    )
    trigger_key = models.CharField(max_length=200)
    status = models.CharField(
        max_length=10,
        choices=[
            (WAITING, _("Waiting")),
            (DONE, _("Done")),
            (SKIPPED, _("Conditions not met")),
            (FAILED, _("Failed")),
            (DRY_RUN, _("Dry run")),
        ],
    )
    explanation = models.JSONField(default=list, blank=True)
    results = models.JSONField(default=list, blank=True)
    child_id = models.IntegerField(null=True, blank=True)
    depth = models.PositiveSmallIntegerField(default=0)
    error = models.CharField(max_length=255, blank=True)
    created = models.DateTimeField(default=timezone.now, db_index=True)
    finished = models.DateTimeField(null=True, blank=True)

    class Meta:
        default_permissions = ()
        ordering = ["-created"]
        constraints = [
            models.UniqueConstraint(
                fields=["rule", "trigger_key"],
                condition=~models.Q(status="dry_run"),
                name="unique_rule_trigger",
            )
        ]


class Notification(models.Model):
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="ly_notifications"
    )
    title = models.CharField(max_length=200)
    body = models.CharField(max_length=500, blank=True)
    link = models.CharField(max_length=200, blank=True)
    created = models.DateTimeField(default=timezone.now)
    read_at = models.DateTimeField(null=True, blank=True)
    dedupe_key = models.CharField(max_length=200, blank=True)

    class Meta:
        default_permissions = ()
        ordering = ["-created"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "dedupe_key"],
                condition=~models.Q(dedupe_key=""),
                name="unique_notification_key",
            )
        ]


class Handover(models.Model):
    model_name = "handover"

    author = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    children = models.ManyToManyField("core.Child", related_name="handovers")
    period_start = models.DateTimeField(verbose_name=_("From"))
    period_end = models.DateTimeField(verbose_name=_("Until"))
    summary = models.JSONField(default=dict, blank=True)
    notes = models.TextField(
        blank=True, max_length=4000, verbose_name=_("Notes for the next person")
    )
    draft = models.BooleanField(
        default=False,
        help_text=_("Prepared automatically; not shared until someone reviews it."),
    )
    created = models.DateTimeField(default=timezone.now)
    acknowledged_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    acknowledged_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        default_permissions = ("view", "add", "change")
        ordering = ["-created"]
        verbose_name = _("Handover")
        verbose_name_plural = _("Handovers")

    def __str__(self):
        return "{} {}".format(_("Handover"), self.created)
