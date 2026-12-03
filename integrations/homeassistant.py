# -*- coding: utf-8 -*-
"""
Home Assistant over MQTT: per-child state topics with discovery.

Published (retained) to ``<prefix>/child_<id>/state``:
``last_feeding``, ``last_diaper``, ``last_sleep`` (ISO times or null) and
``timer`` (name of a running timer or null). Routine events announced by an
automation go to ``<prefix>/event/<name>`` (not retained).
"""

import json

from django.utils import timezone

from core import models as core

ACTIVITY_EVENTS = (
    "feeding.",
    "diaperchange.",
    "sleep.",
    "timer.",
)


def _iso(value):
    return value.isoformat() if value else None


def child_state(child):
    feeding = (
        core.Feeding.objects.filter(child=child)
        .order_by("-end")
        .values_list("end", flat=True)
        .first()
    )
    diaper = (
        core.DiaperChange.objects.filter(child=child)
        .order_by("-time")
        .values_list("time", flat=True)
        .first()
    )
    sleep = (
        core.Sleep.objects.filter(child=child)
        .order_by("-end")
        .values_list("end", flat=True)
        .first()
    )
    timer = (
        core.Timer.objects.filter(child=child, active=True).order_by("-start").first()
    )
    return {
        "last_feeding": _iso(feeding),
        "last_diaper": _iso(diaper),
        "last_sleep": _iso(sleep),
        "timer": str(timer) if timer else None,
        "timer_start": _iso(timer.start) if timer else None,
        "updated": _iso(timezone.now()),
    }


def discovery_messages(prefix, child, label):
    node = "{}_child_{}".format(prefix, child.pk)
    state_topic = "{}/child_{}/state".format(prefix, child.pk)
    device = {
        "identifiers": [node],
        "name": "LittleYears {}".format(label),
        "manufacturer": "LittleYears",
    }
    sensors = [
        ("last_feeding", "Last feeding", "timestamp"),
        ("last_diaper", "Last diaper", "timestamp"),
        ("last_sleep", "Last sleep", "timestamp"),
        ("timer", "Running timer", None),
    ]
    out = []
    for key, name, device_class in sensors:
        config = {
            "name": name,
            "unique_id": "{}_{}".format(node, key),
            "state_topic": state_topic,
            "value_template": "{{{{ value_json.{} }}}}".format(key),
            "device": device,
        }
        if device_class:
            config["device_class"] = device_class
        out.append(
            (
                "homeassistant/sensor/{}/{}/config".format(node, key),
                json.dumps(config),
                True,
            )
        )
    return out


def label_for(child, config, index):
    if config.settings.get("child_names"):
        return child.first_name
    return "Child {}".format(index)


def publish_state(job):
    """Job handler: publish current state for one child (or all)."""
    from integrations import registry

    config = registry.enabled_config("mqtt")
    if config is None:
        return {"skipped": "mqtt disabled"}
    prefix = config.settings.get("prefix") or "littleyears"
    children = list(core.Child.objects.order_by("pk"))
    messages = []
    for index, child in enumerate(children, start=1):
        if job.payload.get("child_id") and child.pk != job.payload["child_id"]:
            continue
        if config.settings.get("discovery", True):
            messages += discovery_messages(
                prefix, child, label_for(child, config, index)
            )
        messages.append(
            (
                "{}/child_{}/state".format(prefix, child.pk),
                json.dumps(child_state(child)),
                True,
            )
        )
    if job.payload.get("event"):
        messages.append(
            (
                "{}/event/{}".format(prefix, job.payload["event"]),
                json.dumps({"event": job.payload["event"], "at": _iso(timezone.now())}),
                False,
            )
        )
    try:
        count = registry.get("mqtt").publish(config, messages)
    except Exception as error:
        config.record_failure(error)
        raise
    config.record_success()
    return {"published": count}


def on_event(event):
    """Outbox subscriber: queue an MQTT update for relevant events."""
    from events.dispatch import schedule
    from integrations import registry

    is_rule_event = event.type.startswith("rule.")
    if not (is_rule_event or event.type.startswith(ACTIVITY_EVENTS)):
        return
    if registry.enabled_config("mqtt") is None:
        return
    payload = {"child_id": event.child_id}
    if is_rule_event:
        payload["event"] = event.type[len("rule.") :]
    schedule(
        "integrations.mqtt",
        timezone.now(),
        "mqtt:{}".format(event.event_id),
        payload,
        max_attempts=4,
    )
