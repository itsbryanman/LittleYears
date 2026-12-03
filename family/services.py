# -*- coding: utf-8 -*-
"""Invitation lifecycle: create, redeem once, revoke."""

import datetime

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.sessions.models import Session
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _
from rest_framework.authtoken.models import Token

from family import scope
from family.models import Invitation, Membership, audit
from family.roles import groups_for_role

MAX_LINK_LIFETIME = datetime.timedelta(days=7)
MAX_ACCESS_LIFETIME = datetime.timedelta(days=90)


def create_invitation(
    created_by,
    label,
    role,
    children,
    access_until,
    link_valid_for=datetime.timedelta(days=2),
    can_view_health=False,
    can_view_media=False,
    request=None,
):
    """
    Create an invitation and return ``(invitation, token)``. The token is
    only available here; the database keeps its digest.
    """
    now = timezone.now()
    children = list(children)
    if not children:
        raise ValidationError(_("Choose at least one child."))
    for child in children:
        if not scope.can_access_child(created_by, child):
            raise ValidationError(_("You cannot invite someone to that child."))
    if access_until <= now:
        raise ValidationError(_("Access must end in the future."))
    if access_until - now > MAX_ACCESS_LIFETIME:
        raise ValidationError(_("Access can last at most 90 days."))
    link_valid_for = min(link_valid_for, MAX_LINK_LIFETIME)
    token = Invitation.new_token()
    with transaction.atomic():
        invitation = Invitation(
            label=label,
            role=role,
            can_view_health=can_view_health,
            can_view_media=can_view_media,
            access_until=access_until,
            expires_at=min(now + link_valid_for, access_until),
            created_by=created_by,
        )
        invitation.set_token(token)
        invitation.save()
        invitation.children.set(children)
        audit(
            "invitation.created",
            actor=created_by,
            target=invitation.pk,
            request=request,
            role=role,
            children=[c.pk for c in children],
            access_until=access_until.isoformat(),
        )
    return invitation, token


def redeem(token, username, password, request=None):
    """
    Turn a usable invitation into a scoped account. Runs in one transaction
    with the invitation row locked, so a link can only ever be used once.
    """
    User = get_user_model()
    found = Invitation.find(token)
    if found is None:
        raise ValidationError(_("This invitation link is not valid."))
    with transaction.atomic():
        invitation = Invitation.objects.select_for_update().get(pk=found.pk)
        if not invitation.is_usable:
            raise ValidationError(_("This invitation link is no longer valid."))
        if User.objects.filter(username__iexact=username).exists():
            raise ValidationError(_("That username is taken."))
        user = User.objects.create_user(username=username, password=password)
        membership = user.membership
        membership.role = invitation.role
        membership.all_children = False
        membership.can_view_media = invitation.can_view_media
        membership.save()
        membership.children.set(invitation.children.all())
        groups = Group.objects.filter(
            name__in=groups_for_role(invitation.role, invitation.can_view_health)
        )
        user.groups.set(groups)
        user.settings.access_expires = invitation.access_until
        user.settings.save()
        invitation.redeemed_at = timezone.now()
        invitation.redeemed_by = user
        invitation.save(update_fields=["redeemed_at", "redeemed_by"])
        audit(
            "invitation.redeemed",
            actor=user,
            target=invitation.pk,
            request=request,
        )
    return user


def end_sessions(user):
    """Delete every session of ``user``. Linear in the session count."""
    for session in Session.objects.filter(expire_date__gt=timezone.now()):
        if str(session.get_decoded().get("_auth_user_id")) == str(user.pk):
            session.delete()


def revoke(invitation, actor, request=None):
    """Revoke an invitation and, if redeemed, the account it created, now."""
    with transaction.atomic():
        invitation = Invitation.objects.select_for_update().get(pk=invitation.pk)
        if invitation.revoked_at is None:
            invitation.revoked_at = timezone.now()
            invitation.save(update_fields=["revoked_at"])
        user = invitation.redeemed_by
        if user is not None:
            user.is_active = False
            user.save(update_fields=["is_active"])
            user.settings.access_expires = invitation.revoked_at
            user.settings.save()
            Token.objects.filter(user=user).delete()
            end_sessions(user)
        audit("invitation.revoked", actor=actor, target=invitation.pk, request=request)
    return invitation


def update_membership(membership, actor, request=None, children=None, **fields):
    """Change a membership's scope or role and record who did it."""
    with transaction.atomic():
        for name, value in fields.items():
            setattr(membership, name, value)
        membership.save()
        if children is not None:
            membership.children.set(children)
        audit(
            "membership.changed",
            actor=actor,
            target=membership.user_id,
            request=request,
            role=membership.role,
            all_children=membership.all_children,
            children=sorted(membership.children.values_list("pk", flat=True)),
            can_view_media=membership.can_view_media,
        )
    scope.clear_cache(membership.user)
    return membership


__all__ = [
    "create_invitation",
    "redeem",
    "revoke",
    "update_membership",
    "Membership",
]
