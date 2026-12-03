# -*- coding: utf-8 -*-
import datetime
import zoneinfo

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from care import rules
from care.models import AutomationRule, CareRoutine, Notification, RuleRun, Task
from core import models as core
from events import dispatch
from events.models import Job


class CareTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_superuser("owner", password="pw")
        cls.child = core.Child.objects.create(
            first_name="Alex", birth_date="2025-01-01"
        )

    def test_pages_render(self):
        self.client.force_login(self.owner)
        routine = CareRoutine.objects.create(name="Bath", time=datetime.time(18, 0))
        routine.steps.create(text="Run water")
        for name, args in [
            ("care:home", []),
            ("care:tasks", []),
            ("care:task-add", []),
            ("care:routines", []),
            ("care:routine-add", []),
            ("care:routine-run", [routine.pk]),
            ("care:rules", []),
            ("care:rule-add", []),
            ("care:handovers", []),
            ("care:handover-add", []),
            ("care:inbox", []),
            ("integrations:status", []),
            ("integrations:configure", ["ntfy"]),
            ("dashboard:today", []),
        ]:
            self.assertEqual(
                self.client.get(reverse(name, args=args)).status_code, 200, name
            )
        self.assertEqual(
            self.client.get(
                reverse("care:rule-add") + "?preset=snack-after-nap"
            ).status_code,
            200,
        )

    def test_rule_fires_once_per_event_after_wait(self):
        rule = AutomationRule.objects.create(
            name="Snack",
            definition=rules.validate(
                {
                    "trigger": {"type": "event", "event": "diaperchange.created"},
                    "wait_minutes": 30,
                    "actions": [
                        {"type": "notify", "message": "Snack time", "to": "everyone"},
                        {
                            "type": "create_task",
                            "title": "Buy diapers",
                            "category": "shopping",
                            "once": True,
                        },
                    ],
                }
            ),
        )
        core.DiaperChange.objects.create(
            child=self.child, time=timezone.now(), wet=True, solid=False
        )
        dispatch.process_outbox()
        run = RuleRun.objects.get(rule=rule)
        self.assertEqual(run.status, RuleRun.WAITING)
        # Replaying the outbox does not fire again.
        from events.models import OutboxEvent

        OutboxEvent.objects.update(processed_at=None)
        dispatch.process_outbox()
        self.assertEqual(RuleRun.objects.filter(rule=rule).count(), 1)
        dispatch.run_jobs(now=timezone.now() + datetime.timedelta(minutes=31))
        run.refresh_from_db()
        self.assertEqual(run.status, RuleRun.DONE)
        self.assertTrue(
            Notification.objects.filter(user=self.owner, body="Snack time").exists()
        )
        self.assertEqual(Task.objects.filter(title="Buy diapers").count(), 1)

    def test_validation_rejects_unknown_actions(self):
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            rules.validate(
                {
                    "trigger": {"type": "manual"},
                    "actions": [{"type": "shell", "cmd": "ls"}],
                }
            )

    @override_settings(TIME_ZONE="America/New_York")
    def test_dst_gap_fires_after_gap(self):
        tz = zoneinfo.ZoneInfo("America/New_York")
        instant = rules._first_valid_instant(datetime.datetime(2026, 3, 8, 2, 30), tz)
        self.assertEqual(
            instant.astimezone(tz).replace(tzinfo=None),
            datetime.datetime(2026, 3, 8, 3, 0),
        )

    def test_handover_and_acknowledge(self):
        other = get_user_model().objects.create_superuser("other", password="pw")
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("care:handover-add"), {"notes": "Slept well"}
        )
        self.assertEqual(response.status_code, 302)
        self.client.force_login(other)
        today = self.client.get(reverse("dashboard:today"))
        self.assertContains(today, "Handover for you")
        from care.models import Handover

        handover = Handover.objects.get()
        self.client.post(
            reverse("care:handover-detail", args=[handover.pk]),
            {"action": "acknowledge"},
        )
        handover.refresh_from_db()
        self.assertEqual(handover.acknowledged_by, other)
