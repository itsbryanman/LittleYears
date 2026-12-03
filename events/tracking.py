# -*- coding: utf-8 -*-
"""
Change records and outbox events for tracked models.

Apps call :func:`track` for each model whose changes should appear in the
history, the sync feed and the automation engine. Upstream Baby Buddy models
are tracked from ``events.apps``.
"""

import logging

from django.db import transaction
from django.db.models.signals import post_delete, post_save

from events.context import current_actor, current_depth, current_source
from events.models import ChangeRecord, OutboxEvent

logger = logging.getLogger(__name__)

#: model class -> options
_tracked = {}


def label(model):
    return model._meta.label_lower


def track(model, event_name=None, child_attr="child_id", emit=True):
    """
    :param event_name: short name used in outbox event types, e.g. "feeding"
        gives "feeding.created". Defaults to the model name.
    :param child_attr: attribute holding the child id, or None
    :param emit: write outbox events (set False for models no rule can use)
    """
    _tracked[model] = {
        "event_name": event_name or model._meta.model_name,
        "child_attr": child_attr,
        "emit": emit,
    }
    post_save.connect(
        _on_save, sender=model, dispatch_uid="events.track.save.{}".format(label(model))
    )
    post_delete.connect(
        _on_delete,
        sender=model,
        dispatch_uid="events.track.delete.{}".format(label(model)),
    )


def tracked_models():
    return dict(_tracked)


def emit(event_type, child_id=None, depth=None, **payload):
    """Queue a domain event in the current transaction."""
    return OutboxEvent.objects.create(
        type=event_type,
        child_id=child_id,
        payload=payload,
        depth=current_depth() if depth is None else depth,
    )


def _child_id(instance, options):
    attr = options["child_attr"]
    if not attr:
        return None
    value = instance
    for part in attr.split("."):
        value = getattr(value, part, None)
        if value is None:
            return None
    return value


def _record(instance, op):
    options = _tracked[type(instance)]
    actor = current_actor()
    child_id = _child_id(instance, options)
    # A savepoint keeps a failure here from poisoning the caller's
    # transaction on databases that abort a transaction on error.
    try:
        with transaction.atomic():
            ChangeRecord.objects.create(
                model=label(type(instance)),
                object_id=str(instance.pk),
                child_id=child_id,
                op=op,
                actor=actor if getattr(actor, "pk", None) else None,
                source=current_source(),
            )
            if options["emit"]:
                verb = {"create": "created", "update": "updated", "delete": "deleted"}[
                    op
                ]
                emit(
                    "{}.{}".format(options["event_name"], verb),
                    child_id=child_id,
                    model=label(type(instance)),
                    object_id=str(instance.pk),
                    actor_id=getattr(actor, "pk", None),
                )
    except Exception:
        logger.exception("Could not record %s of %s.", op, instance)


def _on_save(sender, instance, created, raw=False, **kwargs):
    if raw:
        return
    _record(instance, ChangeRecord.OP_CREATE if created else ChangeRecord.OP_UPDATE)


def _on_delete(sender, instance, **kwargs):
    _record(instance, ChangeRecord.OP_DELETE)


def provenance(instance):
    """
    The first and latest change records for ``instance``: who recorded it and
    when, separately from the event time stored on the record itself.
    """
    records = ChangeRecord.objects.filter(
        model=label(type(instance)), object_id=str(instance.pk)
    ).select_related("actor")
    return records.first(), records.last()
