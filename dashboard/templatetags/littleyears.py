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


@register.filter
def parse_iso(value):
    """An ISO 8601 string (as stored in JSON) as an aware datetime."""
    from django.utils.dateparse import parse_datetime

    if not value:
        return None
    parsed = parse_datetime(str(value))
    if parsed is not None and timezone.is_aware(parsed):
        parsed = timezone.localtime(parsed)
    return parsed
