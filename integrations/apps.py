# -*- coding: utf-8 -*-
from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class IntegrationsConfig(AppConfig):
    name = "integrations"
    verbose_name = _("Integrations")

    def ready(self):
        from events import dispatch

        from integrations import homeassistant
        from integrations.providers import mqtt, ntfy  # noqa: F401 (registration)

        dispatch.subscribe(homeassistant.on_event)
        dispatch.register_job("integrations.mqtt", homeassistant.publish_state)
