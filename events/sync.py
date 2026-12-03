# -*- coding: utf-8 -*-
"""
Offline replay ("push") and the change feed ("pull").

A device records operations while offline, each with a client-generated
UUID, and sends them when it reconnects. Every operation is checked again on
the server (permissions, child scope, validation) as if the user had just
made it. The operation id is stored with its outcome, so a retried upload is
answered with the stored outcome and never applied twice.

Outcomes:

``applied``     the change was made; ``resource_id`` and ``version`` returned
``duplicate``   this op id was already processed; the stored outcome is returned
``conflict``    not applied; the record changed since the device last saw it,
                or a medication dose looks like one already recorded. The user
                reviews these on the "Review offline changes" page.
``rejected``    not applied and never will be (no permission, invalid data)

Versions are change log ids: an update or delete carries the version the
device saw, and a different current version is a conflict. Nothing that
conflicts is merged automatically.
"""

import datetime
import uuid

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.request import Request

from core import models as core_models
from events.context import acting
from events.models import SOURCE_OFFLINE, ChangeRecord, SyncOperation
from events.tracking import label, tracked_models
from family.scope import child_ids, scope_queryset

MAX_OPS = 100
MAX_PULL = 500
SKEW_TOLERANCE = datetime.timedelta(minutes=1)
TIME_FIELDS = ("time", "start", "end")
DUPLICATE_DOSE_WINDOW = datetime.timedelta(minutes=60)


def _resources():
    """resource name -> (model, serializer class). Imported lazily."""
    from api import serializers as v1
    from trackers.api import EntrySerializer
    from trackers.models import TrackerEntry

    return {
        "diaperchange": (core_models.DiaperChange, v1.DiaperChangeSerializer),
        "feeding": (core_models.Feeding, v1.FeedingSerializer),
        "sleep": (core_models.Sleep, v1.SleepSerializer),
        "note": (core_models.Note, v1.NoteSerializer),
        "medication": (core_models.Medication, v1.MedicationSerializer),
        "temperature": (core_models.Temperature, v1.TemperatureSerializer),
        "tummytime": (core_models.TummyTime, v1.TummyTimeSerializer),
        "timer": (core_models.Timer, v1.TimerSerializer),
        "tracker-entry": (TrackerEntry, EntrySerializer),
    }


def current_version(model, pk):
    record = (
        ChangeRecord.objects.filter(model=label(model), object_id=str(pk))
        .order_by("-id")
        .only("id")
        .first()
    )
    return record.id if record else None


def _perm(model, action):
    return "{}.{}_{}".format(model._meta.app_label, action, model._meta.model_name)


def correct_skew(data, skew):
    """Shift event times by the device's clock error."""
    if abs(skew) <= SKEW_TOLERANCE:
        return data
    data = dict(data)
    for name in TIME_FIELDS:
        parsed = parse_datetime(str(data.get(name) or ""))
        if parsed is not None:
            data[name] = (parsed + skew).isoformat()
    return data


def _possible_duplicate_dose(user, data):
    """An existing medication record that this offline dose may repeat."""
    when = parse_datetime(str(data.get("time") or ""))
    if when is None or not data.get("child") or not data.get("name"):
        return None
    candidates = scope_queryset(core_models.Medication.objects.all(), user).filter(
        child_id=data["child"],
        name__iexact=str(data["name"]).strip(),
        time__gte=when - DUPLICATE_DOSE_WINDOW,
        time__lte=when + DUPLICATE_DOSE_WINDOW,
    )
    return candidates.order_by("time").first()


def _outcome(op_id, status, **extra):
    result = {"op_id": str(op_id), "status": status}
    result.update(extra)
    return result


def _drf_request(request):
    """Serializers expect a DRF request; the review page passes a plain one."""
    if isinstance(request, Request):
        return request
    wrapped = Request(request)
    wrapped.user = request.user
    return wrapped


def apply_operation(request, op, skew=datetime.timedelta(), confirmed=False):
    """Apply one operation. Never raises for bad input; returns an outcome."""
    resources = _resources()
    op_type, resource = op.get("type"), op.get("resource")
    if resource not in resources or op_type not in ("create", "update", "delete"):
        return _outcome(op["op_id"], "rejected", code="unsupported")
    model, serializer_class = resources[resource]
    user = request.user
    action = {"create": "add", "update": "change", "delete": "delete"}[op_type]
    if not user.has_perm(_perm(model, action)):
        return _outcome(op["op_id"], "rejected", code="permission_denied")
    data = correct_skew(op.get("data") or {}, skew)
    context = {"request": _drf_request(request)}

    if op_type == "create":
        if resource == "medication" and not confirmed:
            existing = _possible_duplicate_dose(user, data)
            if existing is not None:
                return _outcome(
                    op["op_id"],
                    "conflict",
                    code="possible_duplicate_dose",
                    existing_id=existing.pk,
                    existing_time=existing.time.isoformat(),
                )
        if resource == "timer":
            # Offline timers always belong to the user who started them.
            data.pop("user", None)
        if resource == "tracker-entry":
            data.setdefault("id", op.get("resource_id") or None)
            if not data.get("id"):
                data.pop("id")
        serializer = serializer_class(data=data, context=context)
        if not serializer.is_valid():
            return _outcome(
                op["op_id"], "rejected", code="invalid", errors=serializer.errors
            )
        if resource == "tracker-entry":
            instance = serializer.save(created_by=user)
        elif resource == "timer":
            instance = serializer.save(user=user)
        else:
            instance = serializer.save()
        return _outcome(
            op["op_id"],
            "applied",
            resource_id=str(instance.pk),
            version=current_version(model, instance.pk),
        )

    if resource == "tracker-entry":
        from trackers.access import visible_entries

        visible = visible_entries(user)
    else:
        visible = scope_queryset(model.objects.all(), user)
    try:
        instance = visible.filter(pk=op.get("resource_id")).first()
    except (ValueError, DjangoValidationError):
        instance = None
    version = current_version(model, op.get("resource_id"))
    if op_type == "delete":
        if instance is None:
            # Already gone, or never visible: deleting is idempotent.
            return _outcome(
                op["op_id"], "applied", resource_id=str(op.get("resource_id"))
            )
        if version != op.get("base_version") and not confirmed:
            return _outcome(
                op["op_id"], "conflict", code="stale_version", version=version
            )
        instance.delete()
        return _outcome(op["op_id"], "applied", resource_id=str(op.get("resource_id")))

    if instance is None:
        return _outcome(op["op_id"], "conflict", code="deleted")
    if version != op.get("base_version") and not confirmed:
        return _outcome(op["op_id"], "conflict", code="stale_version", version=version)
    serializer = serializer_class(instance, data=data, partial=True, context=context)
    if not serializer.is_valid():
        return _outcome(
            op["op_id"], "rejected", code="invalid", errors=serializer.errors
        )
    serializer.save()
    return _outcome(
        op["op_id"],
        "applied",
        resource_id=str(instance.pk),
        version=current_version(model, instance.pk),
    )


def push(request, payload):
    """
    Process a batch. Returns ``{"results": [...], "server_time": ...}``.
    Each operation is applied in its own transaction together with its
    SyncOperation row, so a crash never leaves a change without its record.
    """
    user = request.user
    ops = payload.get("operations")
    if not isinstance(ops, list) or len(ops) > MAX_OPS:
        raise ValueError("operations must be a list of at most {}".format(MAX_OPS))
    device_id = str(payload.get("device_id") or "")[:64]
    sent_at = parse_datetime(str(payload.get("sent_at") or ""))
    now = timezone.now()
    skew = (now - sent_at) if sent_at else datetime.timedelta()
    results = []
    for op in ops:
        if not isinstance(op, dict):
            results.append({"status": "rejected", "code": "invalid"})
            continue
        try:
            op_id = uuid.UUID(str(op.get("op_id")))
        except ValueError:
            results.append({"status": "rejected", "code": "invalid_op_id"})
            continue
        op["op_id"] = op_id
        stored = SyncOperation.objects.filter(op_id=op_id).first()
        if stored is not None:
            if stored.user_id != user.pk:
                results.append(_outcome(op_id, "rejected", code="op_id_in_use"))
            else:
                results.append(
                    dict(
                        stored.response,
                        status="duplicate",
                        original_status=stored.status,
                    )
                )
            continue
        try:
            with transaction.atomic():
                with acting(actor=user, source=SOURCE_OFFLINE):
                    try:
                        with transaction.atomic():
                            outcome = apply_operation(request, op, skew=skew)
                    except (DjangoPermissionDenied, DjangoValidationError) as error:
                        outcome = _outcome(
                            op_id, "rejected", code="invalid", errors=_messages(error)
                        )
                SyncOperation.objects.create(
                    op_id=op_id,
                    user=user,
                    device_id=device_id,
                    op_type=str(op.get("type"))[:20],
                    resource=str(op.get("resource"))[:64],
                    resource_id=str(
                        outcome.get("resource_id") or op.get("resource_id") or ""
                    )[:64],
                    status=outcome["status"],
                    response=dict(outcome, request=_safe_request(op)),
                    client_time=parse_datetime(str(op.get("client_time") or "")),
                )
        except IntegrityError:
            # The same op id arrived twice at once; the other request won.
            stored = SyncOperation.objects.filter(op_id=op_id).first()
            results.append(
                dict(stored.response, status="duplicate")
                if stored
                else _outcome(op_id, "rejected", code="retry")
            )
            continue
        outcome.pop("request", None)
        results.append(outcome)
    return {"results": results, "server_time": now.isoformat()}


def _messages(error):
    return getattr(error, "messages", None) or [str(error)]


def _safe_request(op):
    """What is kept of an operation for review: its type, target and data."""
    return {
        "type": op.get("type"),
        "resource": op.get("resource"),
        "resource_id": op.get("resource_id"),
        "base_version": op.get("base_version"),
        "data": op.get("data") or {},
    }


def resolve(request, operation, apply):
    """
    Settle a conflicted operation from the review page: apply it anyway
    (``apply=True``) or discard it.
    """
    with transaction.atomic():
        operation = SyncOperation.objects.select_for_update().get(pk=operation.pk)
        if operation.status not in ("conflict", "rejected"):
            return operation
        if apply and operation.status == "rejected":
            return operation
        if apply:
            op = dict(operation.response.get("request") or {}, op_id=operation.op_id)
            with acting(actor=request.user, source=SOURCE_OFFLINE):
                try:
                    with transaction.atomic():
                        outcome = apply_operation(request, op, confirmed=True)
                except (DjangoPermissionDenied, DjangoValidationError) as error:
                    outcome = _outcome(
                        operation.op_id,
                        "rejected",
                        code="invalid",
                        errors=_messages(error),
                    )
            operation.status = (
                "applied" if outcome["status"] == "applied" else "rejected"
            )
            operation.response = dict(
                outcome, request=operation.response.get("request")
            )
            operation.resource_id = str(
                outcome.get("resource_id") or operation.resource_id
            )[:64]
        else:
            operation.status = "discarded"
            operation.response = dict(operation.response, status="discarded")
        operation.save()
    return operation


def pull(user, cursor, limit=MAX_PULL):
    """
    Changes after ``cursor`` that ``user`` may see. A cursor the server
    cannot continue from (in the future, or not an integer) asks the device
    to start over.
    """
    newest = (
        ChangeRecord.objects.order_by("-id").values_list("id", flat=True).first() or 0
    )
    try:
        cursor = int(cursor)
    except (TypeError, ValueError):
        cursor = None
    if cursor is None or cursor < 0 or cursor > newest:
        return {"reset": True, "cursor": newest, "changes": []}
    allowed = []
    for model in tracked_models():
        if user.has_perm(_perm(model, "view")):
            allowed.append(label(model))
    records = ChangeRecord.objects.filter(id__gt=cursor, model__in=allowed)
    ids = child_ids(user)
    if ids is not None:
        records = records.filter(child_id__in=ids)
    page = list(records.order_by("id")[:limit])
    next_cursor = page[-1].id if page else cursor
    more = len(page) == limit
    from trackers.access import hidden_health_entry_ids

    hidden = hidden_health_entry_ids(user)
    if hidden:
        page = [
            r
            for r in page
            if not (r.model == "trackers.trackerentry" and r.object_id in hidden)
        ]
    return {
        "reset": False,
        "cursor": next_cursor,
        "more": more,
        "changes": [
            {
                "version": r.id,
                "model": r.model,
                "object_id": r.object_id,
                "child": r.child_id,
                "op": r.op,
                "at": r.at.isoformat(),
            }
            for r in page
        ],
    }
