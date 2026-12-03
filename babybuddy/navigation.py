# -*- coding: utf-8 -*-
"""
Primary destinations, shown in the top bar on wide screens and in the
bottom tab bar on phones. Apps add their section with :func:`register`.
"""

from dataclasses import dataclass
from typing import Callable, Optional

from django.urls import reverse


@dataclass
class Destination:
    key: str
    label: str
    icon: str
    url_name: str
    position: int
    prefixes: tuple
    visible: Optional[Callable] = None


_destinations = {}


def register(key, label, icon, url_name, position, prefixes=(), visible=None):
    _destinations[key] = Destination(
        key, label, icon, url_name, position, tuple(prefixes), visible
    )


def for_request(request):
    user = getattr(request, "user", None)
    path = getattr(request, "path", "")
    items = []
    for dest in sorted(_destinations.values(), key=lambda d: d.position):
        if dest.visible is not None and not dest.visible(user):
            continue
        url = reverse(dest.url_name)
        active = any(path.startswith(p) for p in (url,) + dest.prefixes)
        items.append(
            {
                "key": dest.key,
                "label": dest.label,
                "icon": dest.icon,
                "url": url,
                "active": active,
            }
        )
    return items
