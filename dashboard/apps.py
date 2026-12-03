# -*- coding: utf-8 -*-
from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class DashboardConfig(AppConfig):
    name = "dashboard"
    verbose_name = _("Dashboard")

    def ready(self):
        from babybuddy import navigation

        navigation.register("today", _("Today"), "today", "dashboard:today", 10)
        navigation.register(
            "history",
            _("History"),
            "timeline",
            "dashboard:history",
            20,
            prefixes=("/timeline/",),
        )
