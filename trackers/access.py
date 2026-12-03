# -*- coding: utf-8 -*-
"""
Which trackers and entries a user may see.

Two rules on top of Django permissions:

* a tracker limited to some children is only visible to users who can see
  at least one of them, and entries follow the user's child scope;
* trackers in the "Health" category are health records. They need the
  ``trackers.view_health_trackers`` permission, which temporary caregivers
  only receive when they were granted health access.
"""

from django.db.models import Q

from family.scope import child_ids, scope_queryset
from trackers.models import TrackerDefinition, TrackerEntry

HEALTH_CATEGORY = "health"
HEALTH_PERMISSION = "trackers.view_health_trackers"


def can_see_health(user):
    return user.has_perm(HEALTH_PERMISSION)


def visible_definitions(user, queryset=None):
    definitions = queryset if queryset is not None else TrackerDefinition.objects.all()
    ids = child_ids(user)
    if ids is not None:
        definitions = definitions.filter(
            Q(children__isnull=True) | Q(children__in=ids)
        ).distinct()
    if not can_see_health(user):
        definitions = definitions.exclude(category=HEALTH_CATEGORY)
    return definitions


def visible_entries(user, queryset=None):
    entries = queryset if queryset is not None else TrackerEntry.objects.all()
    entries = scope_queryset(entries, user)
    if not can_see_health(user):
        entries = entries.exclude(definition__category=HEALTH_CATEGORY)
    return entries


def hidden_health_entry_ids(user):
    """String ids of entries hidden from ``user`` as health records."""
    if can_see_health(user):
        return set()
    return {
        str(pk)
        for pk in TrackerEntry.objects.filter(
            definition__category=HEALTH_CATEGORY
        ).values_list("pk", flat=True)
    }


def visible_child_ids(user, definition):
    """The definition's child limits, restricted to what ``user`` may see."""
    ids = child_ids(user)
    pks = list(definition.children.values_list("pk", flat=True))
    if ids is None:
        return pks
    return [pk for pk in pks if pk in ids]


def merge_hidden_children(user, definition, chosen):
    """
    Children a scoped editor cannot see must survive their edit: the form
    only offers visible children, so keep the others as they were.
    """
    ids = child_ids(user)
    chosen = list(chosen)
    if ids is None:
        return chosen
    hidden = [c for c in definition.children.all() if c.pk not in ids]
    return chosen + hidden
