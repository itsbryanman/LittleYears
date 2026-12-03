# -*- coding: utf-8 -*-
"""
A small periodic task runner.

Apps register the work they need done in the background (delivering
webhooks, firing routines, importing recall notices, ...) together with how
often it should run. ``manage.py run_worker`` then runs each task when it is
due, one at a time, in a single process.

Every task must be safe to run again after an interruption: anything that
needs to happen exactly once is recorded in the database first (see the
outbox and job tables) and the task only works through those records.
"""

import logging
import time
from dataclasses import dataclass, field
from typing import Callable

from django.db import close_old_connections
from django.utils import timezone

logger = logging.getLogger(__name__)


@dataclass
class Task:
    name: str
    func: Callable
    every: float
    next_run: float = field(default=0.0)


_registry = {}


def register(name, func, every):
    """
    Register a periodic task.
    :param name: unique task name, used in logs and for ``--only``
    :param func: callable receiving the current (aware) datetime; may return a
        number of items processed, which is logged when non-zero
    :param every: minimum number of seconds between runs
    """
    _registry[name] = Task(name=name, func=func, every=float(every))


def tasks():
    return dict(_registry)


def run_task(task, now=None):
    """
    Run one task, reporting rather than raising its failures so one broken
    task (or a database that is briefly unavailable) cannot stop the others.
    :return: the task's result, or None when it failed
    """
    now = now or timezone.now()
    try:
        result = task.func(now)
    except Exception:
        logger.exception("Background task %s failed.", task.name)
        return None
    if result:
        logger.info("Background task %s processed %s item(s).", task.name, result)
    return result


def run_due(only=None, clock=time.monotonic):
    """
    Run every task whose interval has elapsed.
    :param only: optional collection of task names to restrict the run to
    :return: names of the tasks that ran
    """
    ran = []
    current = clock()
    for task in _registry.values():
        if only and task.name not in only:
            continue
        if task.next_run > current:
            continue
        close_old_connections()
        run_task(task)
        task.next_run = clock() + task.every
        ran.append(task.name)
    return ran


def run_forever(only=None, tick=1.0):  # pragma: no cover - loops forever
    while True:
        run_due(only=only)
        time.sleep(tick)
