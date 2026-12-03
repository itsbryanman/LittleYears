# -*- coding: utf-8 -*-
from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class EventsConfig(AppConfig):
    name = "events"
    verbose_name = _("Background work")

    def ready(self):
        from core import models as core_models
        from webhooks.delivery import deliver_pending

        from api import v2

        from . import api, dispatch, tracking, worker

        v2.register_path("sync/push/", api.SyncPush.as_view(), "sync-push")
        v2.register_path("sync/pull/", api.SyncPull.as_view(), "sync-pull")

        for model in (
            core_models.BMI,
            core_models.Child,
            core_models.DiaperChange,
            core_models.Feeding,
            core_models.HeadCircumference,
            core_models.Height,
            core_models.Medication,
            core_models.Note,
            core_models.Pumping,
            core_models.Sleep,
            core_models.Temperature,
            core_models.TummyTime,
            core_models.Weight,
        ):
            tracking.track(
                model, child_attr="pk" if model is core_models.Child else "child_id"
            )
        tracking.track(core_models.Timer)

        worker.register("webhooks", lambda now: deliver_pending(now=now), every=5)
        worker.register("outbox", lambda now: dispatch.process_outbox(now=now), every=2)
        worker.register("jobs", lambda now: dispatch.run_jobs(now=now), every=5)
        worker.register("prune", lambda now: dispatch.prune(now=now), every=3600)
