# -*- coding: utf-8 -*-
import uuid

from django.conf import settings
from django.db import models, transaction
from django.db.models import Max
from django.utils import timezone
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _

from trackers import schema as tracker_schema

CATEGORY_CHOICES = [
    ("other", _("General")),
    ("sleep", _("Sleep")),
    ("meal", _("Food")),
    ("hydration", _("Drinks")),
    ("diaper", _("Diapers and potty")),
    ("health", _("Health")),
    ("memory", _("Learning and play")),
]

ICON_CHOICES = [
    ("note", _("Note")),
    ("activities", _("Activities")),
    ("sleep", _("Sleep")),
    ("feeding", _("Food")),
    ("diaperchange", _("Diaper")),
    ("medication", _("Medication")),
    ("temperature", _("Temperature")),
    ("tummytime", _("Play")),
    ("measurements", _("Measurement")),
    ("clock", _("Clock")),
    ("calendar", _("Calendar")),
    ("camera", _("Camera")),
    ("child", _("Child")),
    ("graph", _("Chart")),
]


class TrackerDefinition(models.Model):
    name = models.CharField(max_length=100, verbose_name=_("Name"))
    slug = models.SlugField(max_length=100, unique=True, editable=False)
    description = models.CharField(
        max_length=255, blank=True, verbose_name=_("Description")
    )
    category = models.CharField(
        max_length=20,
        choices=CATEGORY_CHOICES,
        default="other",
        verbose_name=_("Category"),
    )
    icon = models.CharField(
        max_length=20, choices=ICON_CHOICES, default="note", verbose_name=_("Icon")
    )
    quick_log = models.BooleanField(
        default=False,
        verbose_name=_("Show on Today"),
        help_text=_("Adds a button to the quick log on the Today screen."),
    )
    children = models.ManyToManyField(
        "core.Child",
        blank=True,
        related_name="trackers",
        verbose_name=_("Only for"),
        help_text=_("Leave empty to use this tracker for every child."),
    )
    archived = models.BooleanField(
        default=False,
        verbose_name=_("Archived"),
        help_text=_("Hidden from logging. Existing entries are kept."),
    )
    created = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        default_permissions = ("view", "add", "change", "delete")
        ordering = ["name"]
        permissions = [
            ("view_health_trackers", _("Can see trackers in the Health category")),
        ]
        verbose_name = _("Tracker")
        verbose_name_plural = _("Trackers")

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.name) or "tracker"
            slug, n = base[:90], 2
            while (
                TrackerDefinition.objects.filter(slug=slug).exclude(pk=self.pk).exists()
            ):
                slug = "{}-{}".format(base[:90], n)
                n += 1
            self.slug = slug
        super().save(*args, **kwargs)

    @property
    def current(self):
        return self.revisions.order_by("-number").first()

    def available_for(self, child):
        if self.archived:
            return False
        ids = [c.pk for c in self.children.all()]
        return not ids or child.pk in ids

    def add_revision(self, fields, user=None):
        """Validate ``fields`` and store them as the next revision."""
        with transaction.atomic():
            # Lock the definition so two editors cannot create one number twice.
            TrackerDefinition.objects.select_for_update().get(pk=self.pk)
            previous = [r.fields for r in self.revisions.order_by("number")]
            fields = tracker_schema.validate_schema(fields, previous)
            if previous and fields == previous[-1]:
                return self.revisions.order_by("-number").first()
            number = (self.revisions.aggregate(n=Max("number"))["n"] or 0) + 1
            return TrackerRevision.objects.create(
                definition=self, number=number, fields=fields, created_by=user
            )


class TrackerRevision(models.Model):
    definition = models.ForeignKey(
        TrackerDefinition, on_delete=models.CASCADE, related_name="revisions"
    )
    number = models.PositiveIntegerField()
    fields = models.JSONField()
    created = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        default_permissions = ()
        ordering = ["definition", "number"]
        constraints = [
            models.UniqueConstraint(
                fields=["definition", "number"], name="unique_tracker_revision"
            )
        ]

    def __str__(self):
        return "{} v{}".format(self.definition, self.number)

    @property
    def active_fields(self):
        return [f for f in self.fields if not f.get("retired")]


class TrackerEntry(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    model_name = "trackerentry"
    definition = models.ForeignKey(
        TrackerDefinition, on_delete=models.PROTECT, related_name="entries"
    )
    revision = models.ForeignKey(
        TrackerRevision, on_delete=models.PROTECT, related_name="entries"
    )
    child = models.ForeignKey(
        "core.Child", on_delete=models.CASCADE, related_name="tracker_entries"
    )
    time = models.DateTimeField(
        default=timezone.now, db_index=True, verbose_name=_("Time")
    )
    values = models.JSONField(default=dict, blank=True)
    attachment = models.CharField(max_length=255, blank=True, editable=False)
    attachment_type = models.CharField(max_length=100, blank=True, editable=False)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        default_permissions = ("view", "add", "change", "delete")
        ordering = ["-time"]
        indexes = [models.Index(fields=["child", "time"])]
        verbose_name = _("Tracker entry")
        verbose_name_plural = _("Tracker entries")

    def __str__(self):
        return "{} ({})".format(self.definition, self.child)

    def clean(self):
        from core.models import validate_time

        validate_time(self.time, "time")
        self.values = tracker_schema.validate_values(self.revision.fields, self.values)

    def display(self):
        """[(label, text)] for non-empty values, in schema order."""
        out = []
        for field in self.revision.fields:
            if field["key"] in self.values:
                out.append(
                    (
                        field["label"],
                        tracker_schema.display_value(field, self.values[field["key"]]),
                    )
                )
        return out

    def summary(self, limit=3):
        return " · ".join(
            "{}: {}".format(label, text) for label, text in self.display()[:limit]
        )
