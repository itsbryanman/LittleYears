# -*- coding: utf-8 -*-
"""Child scoping for Django REST Framework."""

from rest_framework import serializers
from rest_framework.filters import BaseFilterBackend

from family.scope import scope_queryset


class ChildScopeFilterBackend(BaseFilterBackend):
    """
    Limit every queryset to the children the requesting user may see.

    DRF's ``get_object()`` filters through the same backends, so this covers
    retrieve, update and delete as well as lists: a record for another child
    is a 404, indistinguishable from one that does not exist.
    """

    def filter_queryset(self, request, queryset, view):
        lookup = getattr(view, "child_scope_lookup", None)
        return scope_queryset(queryset, request.user, child_lookup=lookup)


class ScopedRelatedField(serializers.PrimaryKeyRelatedField):
    """A primary key field that only accepts objects the user may see."""

    def get_queryset(self):
        queryset = super().get_queryset()
        request = self.context.get("request")
        if request is None:
            return queryset
        return scope_queryset(queryset, request.user)
