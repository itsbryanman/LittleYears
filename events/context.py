# -*- coding: utf-8 -*-
"""
Who is making the current change, and through which channel.

Signal handlers have no access to the request, so the middleware and the
sync/automation code set these context variables around their work. Context
variables are per thread and per async task, so concurrent requests never see
each other's values.
"""

import contextlib
import contextvars

from events.models import SOURCE_API, SOURCE_SYSTEM, SOURCE_WEB

_actor = contextvars.ContextVar("littleyears_actor", default=None)
_request = contextvars.ContextVar("littleyears_request", default=None)
_source = contextvars.ContextVar("littleyears_source", default=SOURCE_SYSTEM)
_depth = contextvars.ContextVar("littleyears_depth", default=0)


def current_actor():
    actor = _actor.get()
    if actor is not None:
        return actor
    request = _request.get()
    if request is not None:
        # Resolved lazily: DRF authenticates API tokens inside the view and
        # then sets ``user`` on the underlying request.
        user = getattr(request, "user", None)
        if user is not None and getattr(user, "is_authenticated", False):
            return user
    return None


def current_source():
    return _source.get()


def current_depth():
    return _depth.get()


@contextlib.contextmanager
def acting(actor=None, source=None, depth=None):
    tokens = []
    if actor is not None:
        tokens.append((_actor, _actor.set(actor)))
    if source is not None:
        tokens.append((_source, _source.set(source)))
    if depth is not None:
        tokens.append((_depth, _depth.set(depth)))
    try:
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


class ActorMiddleware:
    """Record the signed-in user and channel for changes made by a request."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        source = SOURCE_API if request.path.startswith("/api/") else SOURCE_WEB
        request_token = _request.set(request)
        source_token = _source.set(source)
        try:
            response = self.get_response(request)
        finally:
            _request.reset(request_token)
            _source.reset(source_token)
        return response
