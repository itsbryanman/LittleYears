# -*- coding: utf-8 -*-
from django.contrib.auth.backends import BaseBackend

from family.roles import granted_permissions

_CACHE = "_littleyears_role_perms"


class RoleBackend(BaseBackend):
    """
    Grants LittleYears feature permissions (custom trackers, routines,
    memories and so on) to members of Baby Buddy's ``caregiver`` and
    ``read_only`` groups, without changing those groups. Authentication is
    left to the other backends; this one only answers permission checks.
    """

    def authenticate(self, request, **credentials):
        return None

    def get_group_permissions(self, user_obj, obj=None):
        if obj is not None or not user_obj.is_active or user_obj.is_anonymous:
            return set()
        cached = getattr(user_obj, _CACHE, None)
        if cached is None:
            names = user_obj.groups.values_list("name", flat=True)
            cached = granted_permissions(names)
            setattr(user_obj, _CACHE, cached)
        return cached

    def get_all_permissions(self, user_obj, obj=None):
        return self.get_group_permissions(user_obj, obj)

    def has_perm(self, user_obj, perm, obj=None):
        return perm in self.get_all_permissions(user_obj, obj)
