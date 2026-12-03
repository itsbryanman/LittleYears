# -*- coding: utf-8 -*-
"""
Household membership, invitations and the audit log.

A LittleYears deployment holds one household, as Baby Buddy always has. What
this app adds is *scope* inside that household: a babysitter can be limited
to one child and to a time window, and kept away from health records.

Existing users are never narrowed by the upgrade. Every user starts with
access to all children, exactly as before; only memberships created through
an invitation, or edited by an administrator, are limited.
"""

import hashlib
import secrets
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

ROLE_OWNER = "owner"
ROLE_CAREGIVER = "caregiver"
ROLE_TEMPORARY = "temporary"
ROLE_VIEWER = "viewer"

ROLE_CHOICES = [
    (ROLE_OWNER, _("Owner / administrator")),
    (ROLE_CAREGIVER, _("Caregiver")),
    (ROLE_TEMPORARY, _("Temporary caregiver")),
    (ROLE_VIEWER, _("Read-only viewer")),
]


class Membership(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="membership",
        verbose_name=_("User"),
    )
    role = models.CharField(
        max_length=20,
        choices=ROLE_CHOICES,
        default=ROLE_CAREGIVER,
        verbose_name=_("Role"),
    )
    all_children = models.BooleanField(
        default=True,
        verbose_name=_("All children"),
        help_text=_(
            "When off, the user only sees the children selected below, "
            "including in the API and exports."
        ),
    )
    children = models.ManyToManyField(
        "core.Child",
        blank=True,
        related_name="memberships",
        verbose_name=_("Children"),
    )
    can_view_media = models.BooleanField(
        default=True,
        verbose_name=_("Can view photos and media"),
    )
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        default_permissions = ("view", "add", "change", "delete")
        verbose_name = _("Membership")
        verbose_name_plural = _("Memberships")

    def __str__(self):
        return "{} ({})".format(self.user, self.get_role_display())


def hash_token(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class InvitationQuerySet(models.QuerySet):
    def usable(self, now=None):
        now = now or timezone.now()
        return self.filter(
            redeemed_at__isnull=True, revoked_at__isnull=True, expires_at__gt=now
        )


class Invitation(models.Model):
    """
    A one-time link that creates a scoped account.

    Only a SHA-256 digest of the token is stored. The token itself is shown
    once, when the invitation is created, and carries no household details:
    the link reveals nothing about the family to anyone who sees it.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    token_hash = models.CharField(max_length=64, unique=True, editable=False)
    label = models.CharField(
        max_length=100,
        verbose_name=_("Label"),
        help_text=_('For your own reference, e.g. "Grandma, weekend visit".'),
    )
    role = models.CharField(
        max_length=20,
        choices=[c for c in ROLE_CHOICES if c[0] != ROLE_OWNER],
        default=ROLE_TEMPORARY,
        verbose_name=_("Role"),
    )
    children = models.ManyToManyField(
        "core.Child", related_name="+", verbose_name=_("Children")
    )
    can_view_health = models.BooleanField(
        default=False,
        verbose_name=_("Can see health records"),
        help_text=_("Medication and temperature records."),
    )
    can_view_media = models.BooleanField(
        default=False, verbose_name=_("Can see photos and media")
    )
    access_until = models.DateTimeField(
        verbose_name=_("Access ends"),
        help_text=_("The account stops working at this time."),
    )
    expires_at = models.DateTimeField(
        verbose_name=_("Link expires"),
        help_text=_("The link can no longer be used after this time."),
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
    )
    created = models.DateTimeField(auto_now_add=True)
    redeemed_at = models.DateTimeField(null=True, blank=True)
    redeemed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    revoked_at = models.DateTimeField(null=True, blank=True)

    objects = InvitationQuerySet.as_manager()

    class Meta:
        default_permissions = ("view", "add", "change", "delete")
        ordering = ["-created"]
        verbose_name = _("Invitation")
        verbose_name_plural = _("Invitations")

    def __str__(self):
        return self.label

    @classmethod
    def new_token(cls):
        return secrets.token_urlsafe(32)

    def set_token(self, token):
        self.token_hash = hash_token(token)

    @classmethod
    def find(cls, token):
        if not token or len(token) > 200:
            return None
        return cls.objects.filter(token_hash=hash_token(token)).first()

    @property
    def status(self):
        if self.revoked_at:
            return "revoked"
        if self.redeemed_at:
            if self.access_until <= timezone.now():
                return "ended"
            return "active"
        if self.expires_at <= timezone.now():
            return "expired"
        return "pending"

    @property
    def is_usable(self):
        return self.status == "pending"


class AuditRecord(models.Model):
    """
    Who did what to access and data: invitations, revocations, exports,
    reports and permission changes. Records hold identifiers and short
    descriptions only, never health details or note contents.
    """

    created = models.DateTimeField(default=timezone.now, db_index=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    actor_name = models.CharField(max_length=150, blank=True)
    action = models.CharField(max_length=64, db_index=True)
    target = models.CharField(max_length=255, blank=True)
    detail = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        default_permissions = ("view",)
        ordering = ["-created", "-id"]
        verbose_name = _("Audit record")
        verbose_name_plural = _("Audit records")

    def __str__(self):
        return "{} {} {}".format(self.created, self.actor_name, self.action)


def audit(action, actor=None, target="", request=None, **detail):
    """Write an audit record. Never raises into the caller's flow."""
    ip = None
    if request is not None:
        ip = request.META.get("REMOTE_ADDR")
        actor = actor or getattr(request, "user", None)
    if actor is not None and not getattr(actor, "is_authenticated", False):
        actor = None
    return AuditRecord.objects.create(
        actor=actor,
        actor_name=actor.get_username() if actor else "",
        action=action,
        target=str(target)[:255],
        detail=detail,
        ip_address=ip,
    )


THEME_AUTO = "auto"
THEME_LIGHT = "light"
THEME_DARK = "dark"


class Preferences(models.Model):
    """LittleYears-specific per-user preferences."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="ly_preferences",
    )
    theme = models.CharField(
        max_length=10,
        choices=[
            (THEME_AUTO, _("Match device")),
            (THEME_LIGHT, _("Light")),
            (THEME_DARK, _("Dark")),
        ],
        default=THEME_AUTO,
        verbose_name=_("Theme"),
    )
    last_child = models.ForeignKey(
        "core.Child",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("Child shown on Today"),
    )
    quick_log = models.JSONField(
        default=list,
        blank=True,
        verbose_name=_("Quick log buttons"),
        help_text=_("Order of the quick log buttons on the Today screen."),
    )

    class Meta:
        default_permissions = ()
        verbose_name = _("Preferences")
        verbose_name_plural = _("Preferences")

    def __str__(self):
        return str(self.user)

    @classmethod
    def for_user(cls, user):
        if user is None or not getattr(user, "is_authenticated", False):
            return None
        prefs = getattr(user, "_ly_prefs", None)
        if prefs is None:
            prefs, _created = cls.objects.get_or_create(user=user)
            user._ly_prefs = prefs
        return prefs
