# -*- coding: utf-8 -*-
import datetime

from django.db import IntegrityError, transaction
from django.utils import timezone

from care.models import CareRoutine, RoutineRun


def open_run(routine, date):
    """The routine's checklist for ``date``, created once."""
    try:
        with transaction.atomic():
            run, _created = RoutineRun.objects.get_or_create(routine=routine, date=date)
    except IntegrityError:
        run = RoutineRun.objects.get(routine=routine, date=date)
    return run


def due_today(now=None, routines=None):
    """[(routine, local datetime, run or None)] for today's routines."""
    from care.rules import _first_valid_instant, household_tz

    now = now or timezone.now()
    tz = household_tz()
    today = now.astimezone(tz).date()
    routines = (
        routines if routines is not None else CareRoutine.objects.filter(active=True)
    )
    runs = {
        r.routine_id: r
        for r in RoutineRun.objects.filter(date=today, routine__in=routines)
    }
    out = []
    for routine in routines.prefetch_related("steps"):
        if not routine.runs_on(today):
            continue
        at = _first_valid_instant(datetime.datetime.combine(today, routine.time), tz)
        out.append((routine, at, runs.get(routine.pk)))
    out.sort(key=lambda item: item[1])
    return out


def process_routines(now=None):
    """Worker task: open today's checklists once their time has come."""
    now = now or timezone.now()
    opened = 0
    for routine, at, run in due_today(now):
        if run is None and at <= now:
            open_run(routine, _local_date(at))
            opened += 1
    return opened


def _local_date(instant):
    from care.rules import household_tz

    return instant.astimezone(household_tz()).date()


def check_step(run, step_id, user, done=True):
    """Tick or untick one step; completes the run when every step is done."""
    from events.tracking import emit

    with transaction.atomic():
        run = RoutineRun.objects.select_for_update().get(pk=run.pk)
        steps = list(run.routine.steps.values_list("pk", flat=True))
        if step_id not in steps:
            raise ValueError("Unknown step")
        checked = dict(run.checked)
        if done:
            checked[str(step_id)] = {"by": user.pk, "at": timezone.now().isoformat()}
        else:
            checked.pop(str(step_id), None)
        run.checked = checked
        complete = all(str(s) in checked for s in steps)
        if complete and run.completed_at is None:
            run.completed_at = timezone.now()
            run.completed_by = user
            emit(
                "routine.completed",
                child_id=run.routine.child_id,
                routine=run.routine_id,
                run=run.pk,
                actor_id=user.pk,
            )
        elif not complete:
            run.completed_at = None
            run.completed_by = None
        run.save()
    return run
