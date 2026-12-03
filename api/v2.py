# -*- coding: utf-8 -*-
"""
LittleYears API, version 2.

New endpoints live here so the original ``/api/`` routes keep their exact
behaviour for existing clients and Home Assistant. Apps register viewsets and
extra paths with :func:`register` and :func:`register_path`.
"""

from django.urls import include, path
from rest_framework import pagination, routers

router = routers.DefaultRouter()
router.include_root_view = True
_extra = []


class Pagination(pagination.LimitOffsetPagination):
    default_limit = 50
    max_limit = 200


def register(prefix, viewset, basename=None):
    router.register(prefix, viewset, basename=basename)


def register_path(route, view, name):
    _extra.append(path(route, view, name=name))


def urlpatterns():
    return [
        path("api/v2/", include((router.urls + _extra, "api-v2"), namespace="api-v2"))
    ]
