# -*- coding: utf-8 -*-
from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class TrackersConfig(AppConfig):
    name = "trackers"
    verbose_name = _("Custom trackers")

    def ready(self):
        from api import v2
        from dashboard import history, panels
        from trackers import api as tracker_api
        from events import tracking
        from family import roles
        from trackers import history as tracker_history
        from trackers.models import TrackerEntry

        tracking.track(TrackerEntry, event_name="tracker")

        entry_rw = [
            "trackers.{}_trackerentry".format(a) for a in ("view", "add", "change")
        ]
        roles.grant(
            roles.caregiver_group_name(), "trackers.view_trackerdefinition", *entry_rw
        )
        roles.grant(
            roles.TEMPORARY_GROUP_NAME, "trackers.view_trackerdefinition", *entry_rw
        )
        roles.grant(
            roles.read_only_group_name(),
            "trackers.view_trackerdefinition",
            "trackers.view_trackerentry",
        )
        # Health trackers follow Baby Buddy's medication records: caregivers
        # and read-only users see those, temporary caregivers only with
        # health access.
        for group in (
            roles.caregiver_group_name(),
            roles.read_only_group_name(),
            roles.HEALTH_GROUP_NAME,
        ):
            roles.grant(group, "trackers.view_health_trackers")

        history.register_source(
            tracker_history.history_source,
            dynamic_categories=tracker_history.history_categories,
        )
        panels.register(30, tracker_history.today_panel)
        v2.register(
            "tracker-definitions", tracker_api.DefinitionViewSet, "tracker-definition"
        )
        v2.register("tracker-entries", tracker_api.EntryViewSet, "tracker-entry")
