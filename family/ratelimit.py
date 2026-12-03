# -*- coding: utf-8 -*-
"""A fixed-window rate limiter on top of Django's cache."""

import time

from django.core.cache import cache


def hit(key, limit, window):
    """
    Count one attempt for ``key``.
    :return: True when the attempt is allowed, False once ``limit`` attempts
        have been made within the current ``window`` seconds.
    """
    bucket = int(time.time() // window)
    cache_key = "ratelimit:{}:{}".format(key, bucket)
    added = cache.add(cache_key, 1, timeout=window + 5)
    if added:
        return True
    try:
        count = cache.incr(cache_key)
    except ValueError:
        cache.set(cache_key, 1, timeout=window + 5)
        return True
    return count <= limit


def client_key(request):
    return request.META.get("REMOTE_ADDR") or "unknown"
