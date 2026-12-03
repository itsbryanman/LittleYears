# -*- coding: utf-8 -*-
from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class CareConfig(AppConfig):
    name = "care"
    verbose_name = _("Care")

    def ready(self):
        from babybuddy import navigation
        from dashboard import panels as today
        from events import dispatch, tracking, worker
        from family import roles

        from care import notify, panels, routines, rules
        from care.models import Handover, Task

        tracking.track(Task, event_name="task")

        navigation.register(
            "care",
            _("Care"),
            "list",
            "care:home",
            30,
            visible=lambda user: user is not None
            and (
                user.has_perm("care.view_task")
                or user.has_perm("care.view_careroutine")
            ),
        )

        everyday = [
            "care.view_task",
            "care.add_task",
            "care.change_task",
            "care.view_careroutine",
            "care.check_careroutine",
            "care.view_handover",
            "care.add_handover",
            "care.change_handover",
        ]
        roles.grant(roles.caregiver_group_name(), *everyday, "care.view_automationrule")
        roles.grant(roles.TEMPORARY_GROUP_NAME, *everyday)
        roles.grant(
            roles.read_only_group_name(),
            "care.view_task",
            "care.view_careroutine",
            "care.view_handover",
            "care.view_automationrule",
        )

        dispatch.subscribe(rules.on_event)
        dispatch.register_job("care.rule_actions", rules.run_delayed)
        dispatch.register_job("care.push", notify.deliver_push)
        worker.register(
            "rule-schedules", lambda now: rules.process_schedules(now), every=30
        )
        worker.register(
            "routines", lambda now: routines.process_routines(now), every=60
        )

        today.register(5, panels.handover_panel)
        today.register(20, panels.upcoming_panel)
