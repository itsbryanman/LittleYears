# -*- coding: utf-8 -*-
import datetime
import re

from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from integrations import secrets

_REDACT = [
    (
        re.compile(r"(?i)(token|key|secret|password|authorization)[=:]\s*\S+"),
        r"\1=[redacted]",
    ),
    (re.compile(r"(?i)bearer\s+\S+"), "Bearer [redacted]"),
    (re.compile(r"https?://[^\s/]*@"), "https://[redacted]@"),
]


def redact(message):
    message = str(message or "")
    for pattern, replacement in _REDACT:
        message = pattern.sub(replacement, message)
    return message[:255]


class IntegrationConfig(models.Model):
    provider = models.SlugField(max_length=50, unique=True)
    enabled = models.BooleanField(default=False)
    settings = models.JSONField(default=dict, blank=True)
    secret_ciphertext = models.TextField(blank=True, editable=False)
    allow_local_network = models.BooleanField(
        default=False,
        verbose_name=_("Allow local network addresses"),
        help_text=_(
            "Needed for services on your home network, such as a self-hosted "
            "ntfy, Home Assistant or Immich server."
        ),
    )
    last_attempt = models.DateTimeField(null=True, blank=True)
    last_success = models.DateTimeField(null=True, blank=True)
    next_retry = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=255, blank=True)
    failures = models.PositiveIntegerField(default=0)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        default_permissions = ("view", "change")
        ordering = ["provider"]
        verbose_name = _("Integration")
        verbose_name_plural = _("Integrations")

    def __str__(self):
        return self.provider

    def set_secret(self, value):
        self.secret_ciphertext = secrets.encrypt(value) if value else ""

    def get_secret(self):
        return secrets.decrypt(self.secret_ciphertext)

    @property
    def has_secret(self):
        return bool(self.secret_ciphertext)

    def record_success(self, now=None):
        now = now or timezone.now()
        self.last_attempt = self.last_success = now
        self.last_error = ""
        self.failures = 0
        self.next_retry = None
        self.save(
            update_fields=[
                "last_attempt",
                "last_success",
                "last_error",
                "failures",
                "next_retry",
            ]
        )

    def record_failure(self, error, now=None, retry_after=None):
        now = now or timezone.now()
        self.last_attempt = now
        self.failures += 1
        self.last_error = redact(error)
        delay = retry_after or min(60 * 2 ** min(self.failures, 10), 24 * 3600)
        self.next_retry = now + datetime.timedelta(seconds=delay)
        self.save(
            update_fields=["last_attempt", "last_error", "failures", "next_retry"]
        )

    def ready(self, now=None):
        now = now or timezone.now()
        return self.enabled and (self.next_retry is None or self.next_retry <= now)


class SyncState(models.Model):
    """A provider's progress through a feed, e.g. the last recall seen."""

    provider = models.SlugField(max_length=50)
    key = models.CharField(max_length=100)
    cursor = models.CharField(max_length=255, blank=True)
    data = models.JSONField(default=dict, blank=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "key"], name="unique_sync_state"
            )
        ]
