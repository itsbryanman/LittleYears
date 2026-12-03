# -*- coding: utf-8 -*-
import datetime

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core import models
from dashboard.today import age_label, sleep_total
from events.models import ChangeRecord


class AgeLabelTestCase(TestCase):
    def test_labels(self):
        today = datetime.date(2026, 12, 2)
        self.assertEqual(age_label(datetime.date(2026, 11, 30), today), "2 days")
        self.assertEqual(age_label(datetime.date(2026, 11, 4), today), "4 weeks")
        self.assertEqual(age_label(datetime.date(2025, 10, 2), today), "14 months")
        self.assertEqual(
            age_label(datetime.date(2022, 10, 2), today), "4 years 2 months"
        )
        self.assertEqual(age_label(datetime.date(2016, 12, 2), today), "10 years")
        self.assertEqual(age_label(datetime.date(2027, 1, 1), today), "not born yet")
        # Not a full month yet on the day before the monthly birthday.
        self.assertEqual(age_label(datetime.date(2025, 12, 3), today), "11 months")


class TodayTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.owner = User.objects.create_superuser("owner", password="pw")
        cls.alex = models.Child.objects.create(
            first_name="Alex", birth_date="2025-10-01"
        )
        cls.bo = models.Child.objects.create(first_name="Bo", birth_date="2024-01-01")

    def setUp(self):
        self.client.force_login(self.owner)

    def test_root_opens_today(self):
        response = self.client.get("/", follow=True)
        self.assertEqual(response.request["PATH_INFO"], "/today/")

    def test_no_children_redirects_to_welcome(self):
        models.Child.objects.all().delete()
        response = self.client.get(reverse("dashboard:today"))
        self.assertRedirects(response, reverse("babybuddy:welcome"))

    def test_empty_state(self):
        response = self.client.get(
            reverse("dashboard:today") + "?child=" + self.alex.slug
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Nothing logged yet today.")
        self.assertContains(response, "None yet")

    def test_child_switch_is_remembered(self):
        self.client.get(reverse("dashboard:today") + "?child=" + self.bo.slug)
        response = self.client.get(reverse("dashboard:today"))
        self.assertEqual(response.context["child"], self.bo)

    def test_unknown_child_404(self):
        response = self.client.get(reverse("dashboard:today") + "?child=nobody")
        self.assertEqual(response.status_code, 404)

    def test_stats_use_real_data(self):
        now = timezone.now()
        models.DiaperChange.objects.create(
            child=self.alex,
            time=now - datetime.timedelta(minutes=38),
            wet=True,
            solid=False,
        )
        response = self.client.get(
            reverse("dashboard:today") + "?child=" + self.alex.slug
        )
        labels = {s["label"]: s for s in response.context["stats"]}
        self.assertIsNotNone(labels["Last diaper"]["since"])
        self.assertIsNone(labels["Last feeding"]["since"])

    def test_quick_log_diaper_backdated_and_undo(self):
        response = self.client.post(
            reverse("dashboard:quick-log"),
            {"action": "diaper_wet", "child": self.alex.pk, "ago": "15"},
        )
        self.assertEqual(response.status_code, 302)
        change = models.DiaperChange.objects.get()
        self.assertTrue(change.wet)
        self.assertFalse(change.solid)
        delta = timezone.now() - change.time
        self.assertTrue(
            datetime.timedelta(minutes=14) < delta < datetime.timedelta(minutes=16)
        )
        # Recording time is kept separately from the event time.
        record = ChangeRecord.objects.get(model="core.diaperchange", op="create")
        self.assertLess(abs((record.at - timezone.now()).total_seconds()), 60)

        page = self.client.get(response.url)
        token = page.context["undo"]["token"]
        response = self.client.post(reverse("dashboard:undo"), {"token": token})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(models.DiaperChange.objects.exists())
        # The token cannot be replayed.
        self.client.post(reverse("dashboard:undo"), {"token": token})
        self.assertFalse(models.DiaperChange.objects.exists())

    def test_undo_rejects_other_users_and_forged_tokens(self):
        self.client.post(
            reverse("dashboard:quick-log"),
            {"action": "diaper_solid", "child": self.alex.pk},
        )
        token = self.client.session["ly_undo"]["token"]
        other = get_user_model().objects.create_superuser("other", password="pw")
        self.client.force_login(other)
        self.client.post(reverse("dashboard:undo"), {"token": token})
        self.client.post(reverse("dashboard:undo"), {"token": "forged"})
        self.assertEqual(models.DiaperChange.objects.count(), 1)

    def test_quick_log_timer_and_finish_link(self):
        self.client.post(
            reverse("dashboard:quick-log"),
            {"action": "timer_sleep", "child": self.alex.pk},
        )
        timer = models.Timer.objects.get()
        self.assertEqual(timer.name, "Sleep")
        response = self.client.get(
            reverse("dashboard:today") + "?child=" + self.alex.slug
        )
        self.assertContains(
            response,
            "{}?timer={}&amp;child={}".format(
                reverse("core:sleep-add"), timer.pk, self.alex.slug
            ),
        )

    def test_quick_log_validation(self):
        url = reverse("dashboard:quick-log")
        self.assertEqual(
            self.client.post(
                url, {"action": "rm -rf", "child": self.alex.pk}
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(url, {"action": "diaper_wet", "child": 9999}).status_code,
            404,
        )
        self.client.post(
            url, {"action": "diaper_wet", "child": self.alex.pk, "ago": "999"}
        )
        change = models.DiaperChange.objects.get()
        self.assertLess(timezone.now() - change.time, datetime.timedelta(minutes=1))

    def test_quick_log_requires_permission(self):
        viewer = get_user_model().objects.create_user("viewer", password="pw")
        viewer.groups.add(Group.objects.get(name="read_only"))
        self.client.force_login(viewer)
        page = self.client.get(reverse("dashboard:today"))
        self.assertEqual(page.context["quick"], [])
        self.client.post(
            reverse("dashboard:quick-log"),
            {"action": "diaper_wet", "child": self.alex.pk},
        )
        self.assertFalse(models.DiaperChange.objects.exists())

    def test_get_is_not_allowed_for_quick_log(self):
        self.assertEqual(
            self.client.get(reverse("dashboard:quick-log")).status_code, 405
        )


class SleepTotalTestCase(TestCase):
    def test_overlapping_sleep_is_clipped_to_day(self):
        child = models.Child.objects.create(first_name="C", birth_date="2025-01-01")
        start = timezone.make_aware(datetime.datetime(2026, 3, 10))
        end = start + datetime.timedelta(days=1)
        models.Sleep.objects.create(
            child=child,
            start=start - datetime.timedelta(hours=2),
            end=start + datetime.timedelta(hours=1),
        )
        models.Sleep.objects.create(
            child=child,
            start=start + datetime.timedelta(hours=13),
            end=start + datetime.timedelta(hours=14, minutes=30),
        )
        total, count = sleep_total(child, start, end)
        self.assertEqual(count, 2)
        self.assertEqual(total, datetime.timedelta(hours=2, minutes=30))


class HistoryTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.owner = User.objects.create_superuser("owner", password="pw")
        cls.helper = User.objects.create_superuser("helper", password="pw")
        cls.alex = models.Child.objects.create(
            first_name="Alex", birth_date="2025-01-01"
        )

    def log_as(self, user, minutes_ago):
        self.client.force_login(user)
        self.client.post(
            reverse("dashboard:quick-log"),
            {"action": "diaper_wet", "child": self.alex.pk, "ago": str(minutes_ago)},
        )

    def test_history_filters_and_provenance(self):
        self.log_as(self.owner, 0)
        self.log_as(self.helper, 60)
        models.Note.objects.create(child=self.alex, note="hello there")
        day = timezone.localdate(models.Note.objects.get().time)
        url = reverse("dashboard:history") + "?date=" + day.isoformat()
        self.client.force_login(self.owner)
        response = self.client.get(url)
        events = response.context["events"]
        diapers = [e for e in events if e["model_name"] == "diaperchange"]
        self.assertEqual(len(diapers), 2)
        late = [e for e in diapers if e["recorded_by"] == self.helper][0]
        self.assertTrue(late["recorded_later"])
        self.assertContains(response, "Recorded by helper at")

        response = self.client.get(url + "&category=note")
        self.assertEqual(
            {e["model_name"] for e in response.context["events"]}, {"note"}
        )
        response = self.client.get(url + "&caregiver={}".format(self.helper.pk))
        self.assertEqual(len(response.context["events"]), 1)

    def test_future_date_clamped_and_bad_date_ignored(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("dashboard:history") + "?date=2999-01-01")
        self.assertEqual(response.context["day"], timezone.localdate())
        self.assertIsNone(response.context["next_day"])
        response = self.client.get(reverse("dashboard:history") + "?date=nonsense")
        self.assertEqual(response.status_code, 200)

    def test_edit_link_hidden_without_permission(self):
        models.Note.objects.create(child=self.alex, note="n")
        viewer = get_user_model().objects.create_user("viewer", password="pw")
        viewer.groups.add(Group.objects.get(name="read_only"))
        self.client.force_login(viewer)
        response = self.client.get(reverse("dashboard:history"))
        self.assertTrue(response.context["events"])
        self.assertFalse(any(e["can_edit"] for e in response.context["events"]))


class CompactDurationTestCase(TestCase):
    def test_formats(self):
        from dashboard.today import compact_duration

        td = datetime.timedelta
        self.assertEqual(compact_duration(td(seconds=20)), "under a minute")
        self.assertEqual(compact_duration(td(minutes=38)), "38m")
        self.assertEqual(compact_duration(td(hours=2, minutes=16)), "2h 16m")
        self.assertEqual(compact_duration(td(days=3, hours=4, minutes=5)), "3d 4h")
