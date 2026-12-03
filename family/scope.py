# -*- coding: utf-8 -*-
"""
Which children a user may see.

Every list, detail view, form, API endpoint, export and report that touches
child data goes through these helpers. A user with no membership, or with
``all_children`` set, sees every child: that is Baby Buddy's behaviour and
upgrading must not take access away from anyone. A scoped membership limits
the user to its selected children.

Model-level permissions (what kind of record a user may view or change) are
still Django permissions and are checked separately.
"""

from django.core.exceptions import FieldDoesNotExist, PermissionDenied
from django.db.models import Q

from core.models import Child

_CACHE_ATTR = "_littleyears_child_scope"


def membership_for(user):
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    try:
        return user.membership
    except Exception:
        return None


def child_ids(user):
    """
    The ids of the children ``user`` may see, or ``None`` meaning all of them.
    Cached on the user object for the duration of a request.
    """
    if user is None or not getattr(user, "is_authenticated", False):
        return frozenset()
    cached = getattr(user, _CACHE_ATTR, False)
    if cached is not False:
        return cached
    membership = membership_for(user)
    if user.is_superuser or membership is None or membership.all_children:
        ids = None
    else:
        ids = frozenset(membership.children.values_list("pk", flat=True))
    try:
        setattr(user, _CACHE_ATTR, ids)
    except AttributeError:  # pragma: no cover - immutable user objects
        pass
    return ids


def clear_cache(user):
    if hasattr(user, _CACHE_ATTR):
        delattr(user, _CACHE_ATTR)


def is_scoped(user):
    return child_ids(user) is not None


def visible_children(user):
    ids = child_ids(user)
    if ids is None:
        return Child.objects.all()
    return Child.objects.filter(pk__in=ids)


def can_access_child(user, child):
    if child is None:
        return True
    ids = child_ids(user)
    if ids is None:
        return True
    pk = child.pk if isinstance(child, Child) else child
    try:
        return int(pk) in ids
    except (TypeError, ValueError):
        return False


def require_child(user, child):
    if not can_access_child(user, child):
        raise PermissionDenied


def can_view_media(user):
    membership = membership_for(user)
    if user is not None and getattr(user, "is_superuser", False):
        return True
    return membership is None or membership.can_view_media


def _child_field(model):
    try:
        field = model._meta.get_field("child")
    except FieldDoesNotExist:
        return None
    if getattr(field, "related_model", None) is not Child:
        return None
    return field


def scope_queryset(queryset, user, child_lookup=None):
    """
    Restrict ``queryset`` to rows for children ``user`` may see.

    Models with a ``child`` foreign key are filtered on it; ``Child`` itself is
    filtered on its primary key; other models are returned unchanged unless
    ``child_lookup`` names the path to the child. Rows without a child (an
    unassigned timer, for example) stay visible to their own user only.
    """
    ids = child_ids(user)
    if ids is None:
        return queryset
    model = queryset.model
    if model is Child:
        return queryset.filter(pk__in=ids)
    if child_lookup:
        return queryset.filter(**{"{}__in".format(child_lookup): ids})
    field = _child_field(model)
    if field is None:
        return queryset
    condition = Q(child_id__in=ids)
    if field.null:
        try:
            model._meta.get_field("user")
            condition |= Q(child__isnull=True, user=user)
        except FieldDoesNotExist:
            condition |= Q(child__isnull=True)
    return queryset.filter(condition)


class ChildScopedQuerysetMixin:
    """For class-based views: limit ``get_queryset()`` to visible children."""

    def get_queryset(self):
        return scope_queryset(super().get_queryset(), self.request.user)
