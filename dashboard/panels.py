# -*- coding: utf-8 -*-
"""
Sections other apps contribute to the Today screen.

A panel is a function ``panel(request, child)`` returning ``None`` (nothing
to show) or a dict with ``template`` and ``context``. Panels are rendered in
order of ``position``. A panel that fails is skipped: a broken integration
must never stop a parent from logging care.
"""

import logging

logger = logging.getLogger(__name__)

_panels = []


def register(position, func):
    _panels.append((position, func))
    _panels.sort(key=lambda item: item[0])
    return func


def render_panels(request, child):
    rendered = []
    for _position, func in _panels:
        try:
            panel = func(request, child)
        except Exception:
            logger.exception("Today panel %s failed.", getattr(func, "__name__", func))
            continue
        if panel:
            rendered.append(panel)
    return rendered
