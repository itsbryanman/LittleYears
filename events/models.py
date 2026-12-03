# -*- coding: utf-8 -*-
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

SOURCE_WEB = "web"
SOURCE_API = "api"
SOURCE_OFFLINE = "offline"
SOURCE_AUTOMATION = "automation"
SOURCE_SYSTEM = "system"

SOURCE_CHOICES = [
    (SOURCE_WEB, _("Web")),
    (SOURCE_API, _("API")),
    (SOURCE_OFFLINE, _("Offline device")),
    (SOURCE_AUTOMATION, _("Routine")),
    (SOURCE_SYSTEM, _("System")),
]


class ChangeRecord(models.Model):
    """
    One create, update or delete of a tracked record.

    The table is append-only. It answers "who recorded this, and when" (the
    recording time, kept apart from the event time a caregiver enters), and
    its increasing primary key is the cursor of the sync change feed: a
    device asks for everything after the last id it saw. Deletions stay here
    as tombstones so devices learn about them.

    Rows carry identifiers only, never record contents.
    """

    OP_CREATE = "create"
    OP_UPDATE = "update"
    OP_DELETE = "delete"

    id = models.BigAutoField(primary_key=True)
    model = models.CharField(max_length=100, db_index=True)
    object_id = models.CharField(max_length=64)
    child_id = models.IntegerField(null=True, blank=True, db_index=True)
    op = models.CharField(
        max_length=10,
        choices=[
            (OP_CREATE, OP_CREATE),
            (OP_UPDATE, OP_UPDATE),
            (OP_DELETE, OP_DELETE),
        ],
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES, default=SOURCE_WEB)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        default_permissions = ()
        indexes = [models.Index(fields=["model", "object_id"])]
        ordering = ["id"]

    def __str__(self):
        return "{} {} {}".format(self.op, self.model, self.object_id)


class OutboxEvent(models.Model):
    """
    A domain event, written in the same transaction as the change it
    describes and processed afterwards by the worker. If the transaction rolls
    back, the event never existed; if the worker stops, the event waits.
    """

    id = models.BigAutoField(primary_key=True)
    event_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    type = models.CharField(max_length=64, db_index=True)
    child_id = models.IntegerField(null=True, blank=True)
    payload = models.JSONField(default=dict, blank=True)
    #: How many automation steps led to this event. Events caused by a
    #: routine carry the depth of their cause plus one, which bounds loops.
    depth = models.PositiveSmallIntegerField(default=0)
    created = models.DateTimeField(default=timezone.now, db_index=True)
    processed_at = models.DateTimeField(null=True, blank=True, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt = models.DateTimeField(default=timezone.now)
    last_error = models.CharField(max_length=255, blank=True)

    class Meta:
        default_permissions = ()
        ordering = ["id"]

    def __str__(self):
        return "{} {}".format(self.type, self.event_id)


class Job(models.Model):
    """
    Work scheduled for a specific time: a delayed reminder, a routine due in
    the evening, a retry. Jobs survive restarts; a job left running by a
    worker that died is picked up again once its lock expires.

    ``idempotency_key`` makes scheduling the same work twice a no-op.
    """

    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (PENDING, _("Pending")),
        (RUNNING, _("Running")),
        (DONE, _("Done")),
        (FAILED, _("Failed")),
        (CANCELLED, _("Cancelled")),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=64, db_index=True)
    payload = models.JSONField(default=dict, blank=True)
    run_at = models.DateTimeField(db_index=True)
    idempotency_key = models.CharField(max_length=200, unique=True)
    status = models.CharField(
        max_length=12, choices=STATUS_CHOICES, default=PENDING, db_index=True
    )
    attempts = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=5)
    locked_until = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=255, blank=True)
    result = models.JSONField(default=dict, blank=True)
    created = models.DateTimeField(default=timezone.now)
    finished = models.DateTimeField(null=True, blank=True)

    class Meta:
        default_permissions = ()
        ordering = ["run_at"]

    def __str__(self):
        return "{} at {}".format(self.kind, self.run_at)


class SyncOperation(models.Model):
    """
    An operation replayed from an offline device. The client-generated
    ``op_id`` is unique, so a retried upload is answered with the stored
    outcome instead of being applied twice.
    """

    op_id = models.UUIDField(primary_key=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    device_id = models.CharField(max_length=64)
    op_type = models.CharField(max_length=20)
    resource = models.CharField(max_length=64)
    resource_id = models.CharField(max_length=64, blank=True)
    status = models.CharField(max_length=20)
    response = models.JSONField(default=dict, blank=True)
    client_time = models.DateTimeField(null=True, blank=True)
    received = models.DateTimeField(default=timezone.now)

    class Meta:
        default_permissions = ()
        ordering = ["received"]
