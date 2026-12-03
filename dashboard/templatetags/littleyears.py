# -*- coding: utf-8 -*-
from django import template
from django.utils import timezone

from dashboard.today import compact_duration

register = template.Library()


@register.filter
def compact(value):
    """A timedelta as "2h 16m"."""
    if value is None:
        return ""
    return compact_duration(value)


@register.filter
def compact_since(value, now=None):
    """Time since a datetime as "2h 16m"."""
    if value is None:
        return ""
    return compact_duration((now or timezone.now()) - value)
