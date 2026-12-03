# -*- coding: utf-8 -*-
"""
Groups that back the household roles.

Baby Buddy already has a ``read_only`` and a ``caregiver`` group. LittleYears
adds two more so a temporary caregiver can be kept away from health records:

``temporary_caregiver``
    logs day-to-day care (feedings, diapers, sleep, notes, timers) but has no
    access to medication or temperature records.
``health_records``
    medication and temperature records, granted on top of another role.

Apps add their own permissions to a role with :func:`grant`.
"""

from django.conf import settings

TEMPORARY_GROUP_NAME = "temporary_caregiver"
HEALTH_GROUP_NAME = "health_records"

#: group name -> set of "app_label.codename"
_grants = {}


def grant(group_name, *perms):
    _grants.setdefault(group_name, set()).update(perms)


def caregiver_group_name():
    return settings.BABY_BUDDY["CAREGIVER_GROUP_NAME"]


def read_only_group_name():
    return settings.BABY_BUDDY["READ_ONLY_GROUP_NAME"]


grant(
    TEMPORARY_GROUP_NAME,
    *["core.view_{}".format(m) for m in ("child", "timer", "feeding")],
    *["core.view_{}".format(m) for m in ("diaperchange", "sleep", "weight")],
    *["core.view_{}".format(m) for m in ("note", "tummytime")],
    *[
        "core.{}_{}".format(action, m)
        for action in ("add", "change")
        for m in ("timer", "feeding", "diaperchange", "sleep", "note", "tummytime")
    ],
)
grant(
    HEALTH_GROUP_NAME,
    *[
        "core.{}_{}".format(action, m)
        for action in ("view", "add", "change")
        for m in ("medication", "temperature")
    ],
)


def upstream_group_names():
    return {caregiver_group_name(), read_only_group_name()}


def granted_permissions(group_names):
    """
    LittleYears permissions that come with membership of Baby Buddy's own
    groups. These are granted by :class:`family.backends.RoleBackend` rather
    than stored on the groups, so Baby Buddy's group definitions stay exactly
    as upstream ships them.
    """
    perms = set()
    for name in upstream_group_names() & set(group_names):
        perms |= _grants.get(name, set())
    return perms


def sync_groups(sender=None, **kwargs):
    """
    Create LittleYears' own role groups and add their permissions. Grants
    for Baby Buddy's groups are left to the authentication backend.
    Idempotent.
    """
    from django.contrib.auth.models import Group, Permission

    upstream = upstream_group_names()
    for group_name, perms in _grants.items():
        if group_name in upstream:
            continue
        group, _created = Group.objects.get_or_create(name=group_name)
        found = []
        for perm in perms:
            app_label, codename = perm.split(".", 1)
            permission = Permission.objects.filter(
                content_type__app_label=app_label, codename=codename
            ).first()
            if permission:
                found.append(permission)
        if found:
            group.permissions.add(*found)


def groups_for_role(role, can_view_health=False):
    from family.models import ROLE_CAREGIVER, ROLE_TEMPORARY, ROLE_VIEWER

    names = []
    if role == ROLE_VIEWER:
        names.append(read_only_group_name())
    elif role == ROLE_CAREGIVER:
        names.append(caregiver_group_name())
    elif role == ROLE_TEMPORARY:
        names.append(TEMPORARY_GROUP_NAME)
        if can_view_health:
            names.append(HEALTH_GROUP_NAME)
    return names


def derive_role(user):
    """The role an existing (pre-membership) user effectively has."""
    from family.models import ROLE_CAREGIVER, ROLE_OWNER, ROLE_VIEWER

    if user.is_superuser or user.is_staff:
        return ROLE_OWNER
    names = set(user.groups.values_list("name", flat=True))
    if read_only_group_name() in names and caregiver_group_name() not in names:
        return ROLE_VIEWER
    return ROLE_CAREGIVER
