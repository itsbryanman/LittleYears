# -*- coding: utf-8 -*-
from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class EventsConfig(AppConfig):
    name = "events"
    verbose_name = _("Background work")

    def ready(self):
        from webhooks.delivery import deliver_pending

        from . import worker

        worker.register("webhooks", lambda now: deliver_pending(now=now), every=5)
