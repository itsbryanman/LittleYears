# -*- coding: utf-8 -*-
import datetime
import uuid

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from core import models
from events.models import ChangeRecord, SyncOperation
from events.sync import current_version


def op(resource, data=None, op_type="create", **extra):
    payload = {
        "op_id": str(uuid.uuid4()),
        "type": op_type,
        "resource": resource,
        "data": data or {},
        "client_time": timezone.now().isoformat(),
    }
    payload.update(extra)
    return payload


class SyncTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.owner = User.objects.create_superuser("owner", password="pw")
        cls.carer = User.objects.create_user("carer", password="pw")
        cls.carer.groups.add(Group.objects.get(name="caregiver"))
        cls.alex = models.Child.objects.create(
            first_name="Alex", birth_date="2025-01-01"
        )
        cls.bo = models.Child.objects.create(first_name="Bo", birth_date="2024-01-01")
        m = cls.carer.membership
        m.all_children = False
        m.save()
        m.children.set([cls.alex])

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.carer)

    def push(self, *ops, sent_at=None, api=None):
        body = {
            "device_id": "test-device",
            "sent_at": (sent_at or timezone.now()).isoformat(),
            "operations": list(ops),
        }
        response = (api or self.api).post("/api/v2/sync/push/", body, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["results"]

    def diaper(self, minutes_ago=5, child=None):
        return op(
            "diaperchange",
            {
                "child": (child or self.alex).pk,
                "time": (
                    timezone.now() - datetime.timedelta(minutes=minutes_ago)
                ).isoformat(),
                "wet": True,
                "solid": False,
            },
        )

    def test_create_applies_once_even_when_retried(self):
        operation = self.diaper()
        first = self.push(operation)[0]
        self.assertEqual(first["status"], "applied")
        self.assertTrue(first["version"])
        again = self.push(operation)[0]
        self.assertEqual(again["status"], "duplicate")
        self.assertEqual(again["resource_id"], first["resource_id"])
        self.assertEqual(models.DiaperChange.objects.count(), 1)
        record = ChangeRecord.objects.get(model="core.diaperchange", op="create")
        self.assertEqual((record.source, record.actor), ("offline", self.carer))

    def test_op_id_of_another_user_is_refused(self):
        operation = self.diaper()
        self.push(operation)
        owner_api = APIClient()
        owner_api.force_authenticate(self.owner)
        result = self.push(operation, api=owner_api)[0]
        self.assertEqual(result["status"], "rejected")

    def test_scope_and_permissions_rechecked_on_replay(self):
        results = self.push(
            self.diaper(child=self.bo), op("pumping", {"child": self.alex.pk})
        )
        self.assertEqual([r["status"] for r in results], ["rejected", "rejected"])
        self.assertEqual(results[1]["code"], "unsupported")
        self.assertFalse(models.DiaperChange.objects.exists())

    def test_revoked_permission(self):
        self.carer.groups.clear()
        api = APIClient()
        api.force_authenticate(get_user_model().objects.get(pk=self.carer.pk))
        result = self.push(self.diaper(), api=api)[0]
        self.assertEqual(
            (result["status"], result["code"]), ("rejected", "permission_denied")
        )

    def test_clock_skew_is_corrected(self):
        # The device clock runs 30 minutes fast: its "5 minutes ago" is in
        # the server's future and would be refused without correction.
        fast = timezone.now() + datetime.timedelta(minutes=30)
        operation = op(
            "diaperchange",
            {
                "child": self.alex.pk,
                "time": (fast - datetime.timedelta(minutes=5)).isoformat(),
                "wet": True,
                "solid": False,
            },
        )
        result = self.push(operation, sent_at=fast)[0]
        self.assertEqual(result["status"], "applied")
        change = models.DiaperChange.objects.get()
        self.assertLess(
            abs((timezone.now() - change.time) - datetime.timedelta(minutes=5)),
            datetime.timedelta(minutes=1),
        )

    def test_stale_update_is_a_conflict_and_never_overwrites(self):
        created = self.push(op("note", {"child": self.alex.pk, "note": "first"}))[0]
        note = models.Note.objects.get()
        version = created["version"]
        # Someone edits on another device.
        note.note = "edited elsewhere"
        note.save()
        result = self.push(
            op(
                "note",
                {"note": "offline edit"},
                "update",
                resource_id=str(note.pk),
                base_version=version,
            )
        )[0]
        self.assertEqual(
            (result["status"], result["code"]), ("conflict", "stale_version")
        )
        note.refresh_from_db()
        self.assertEqual(note.note, "edited elsewhere")
        # With the current version the update applies.
        result = self.push(
            op(
                "note",
                {"note": "offline edit"},
                "update",
                resource_id=str(note.pk),
                base_version=current_version(models.Note, note.pk),
            )
        )[0]
        self.assertEqual(result["status"], "applied")

    def test_caregiver_cannot_delete(self):
        created = self.push(op("note", {"child": self.alex.pk, "note": "x"}))[0]
        delete = op(
            "note",
            op_type="delete",
            resource_id=created["resource_id"],
            base_version=created["version"],
        )
        self.assertEqual(self.push(delete)[0]["code"], "permission_denied")
        self.assertTrue(models.Note.objects.exists())

    def test_update_of_deleted_record_conflicts_and_delete_is_idempotent(self):
        owner_api = APIClient()
        owner_api.force_authenticate(self.owner)
        created = self.push(op("note", {"child": self.alex.pk, "note": "x"}))[0]
        delete = op(
            "note",
            op_type="delete",
            resource_id=created["resource_id"],
            base_version=created["version"],
        )
        self.assertEqual(self.push(delete, api=owner_api)[0]["status"], "applied")
        result = self.push(
            op(
                "note",
                {"note": "y"},
                "update",
                resource_id=created["resource_id"],
                base_version=created["version"],
            )
        )[0]
        self.assertEqual(result["code"], "deleted")
        again = op("note", op_type="delete", resource_id=created["resource_id"])
        self.assertEqual(self.push(again, api=owner_api)[0]["status"], "applied")

    def test_possible_duplicate_medication_is_held_for_review(self):
        when = timezone.now() - datetime.timedelta(minutes=10)
        models.Medication.objects.create(child=self.alex, name="Paracetamol", time=when)
        dose = op(
            "medication",
            {
                "child": self.alex.pk,
                "name": "paracetamol",
                "time": (when + datetime.timedelta(minutes=5)).isoformat(),
            },
        )
        result = self.push(dose)[0]
        self.assertEqual(
            (result["status"], result["code"]), ("conflict", "possible_duplicate_dose")
        )
        self.assertEqual(models.Medication.objects.count(), 1)
        # A retry does not slip it through either.
        self.assertEqual(self.push(dose)[0]["status"], "duplicate")
        self.assertEqual(models.Medication.objects.count(), 1)

        self.client.force_login(self.carer)
        page = self.client.get(reverse("events:review"))
        self.assertContains(page, "already recorded near this time")
        self.client.post(
            reverse("events:review"), {"op_id": dose["op_id"], "decision": "apply"}
        )
        self.assertEqual(models.Medication.objects.count(), 2)
        stored = SyncOperation.objects.get(op_id=dose["op_id"])
        self.assertEqual(stored.status, "applied")
        # Resolving twice does nothing more.
        self.client.post(
            reverse("events:review"), {"op_id": dose["op_id"], "decision": "apply"}
        )
        self.assertEqual(models.Medication.objects.count(), 2)

    def test_discard_conflict(self):
        when = timezone.now() - datetime.timedelta(minutes=10)
        models.Medication.objects.create(child=self.alex, name="Ibuprofen", time=when)
        dose = op(
            "medication",
            {"child": self.alex.pk, "name": "Ibuprofen", "time": when.isoformat()},
        )
        self.push(dose)
        self.client.force_login(self.carer)
        self.client.post(
            reverse("events:review"), {"op_id": dose["op_id"], "decision": "discard"}
        )
        self.assertEqual(
            SyncOperation.objects.get(op_id=dose["op_id"]).status, "discarded"
        )
        self.assertEqual(models.Medication.objects.count(), 1)

    def test_other_users_conflicts_are_not_reviewable(self):
        when = timezone.now() - datetime.timedelta(minutes=10)
        models.Medication.objects.create(child=self.alex, name="Ibuprofen", time=when)
        dose = op(
            "medication",
            {"child": self.alex.pk, "name": "Ibuprofen", "time": when.isoformat()},
        )
        self.push(dose)
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("events:review"), {"op_id": dose["op_id"], "decision": "apply"}
        )
        self.assertEqual(response.status_code, 404)

    def test_timer_owner_cannot_be_forged(self):
        result = self.push(
            op("timer", {"child": self.alex.pk, "name": "Sleep", "user": self.owner.pk})
        )[0]
        self.assertEqual(result["status"], "applied")
        self.assertEqual(models.Timer.objects.get().user, self.carer)

    def test_invalid_payloads(self):
        bad = self.api.post("/api/v2/sync/push/", {"operations": "nope"}, format="json")
        self.assertEqual(bad.status_code, 400)
        too_many = self.api.post(
            "/api/v2/sync/push/",
            {"operations": [self.diaper() for _ in range(101)]},
            format="json",
        )
        self.assertEqual(too_many.status_code, 400)
        results = self.push(
            {"op_id": "not-a-uuid"},
            op("diaperchange", {"child": self.alex.pk, "wet": "maybe"}),
        )
        self.assertEqual([r["status"] for r in results], ["rejected", "rejected"])
        anonymous = APIClient().post(
            "/api/v2/sync/push/", {"operations": []}, format="json"
        )
        self.assertIn(anonymous.status_code, (401, 403))


class PullTestCase(SyncTestCase):
    def test_pull_feed_with_tombstones_and_scope(self):
        bo_note = models.Note.objects.create(child=self.bo, note="hidden")
        start = self.api.get("/api/v2/sync/pull/?cursor=0").json()
        self.assertFalse(start["reset"])
        self.assertNotIn(
            str(bo_note.pk),
            [c["object_id"] for c in start["changes"] if c["model"] == "core.note"],
        )
        cursor = start["cursor"]
        note = models.Note.objects.create(child=self.alex, note="visible")
        note_id = note.pk
        note.delete()
        page = self.api.get("/api/v2/sync/pull/?cursor={}".format(cursor)).json()
        ops = [
            (c["object_id"], c["op"])
            for c in page["changes"]
            if c["model"] == "core.note"
        ]
        self.assertEqual(ops, [(str(note_id), "create"), (str(note_id), "delete")])

    def test_cursor_from_the_future_resets(self):
        page = self.api.get("/api/v2/sync/pull/?cursor=99999999").json()
        self.assertTrue(page["reset"])
        page = self.api.get("/api/v2/sync/pull/?cursor=abc").json()
        self.assertTrue(page["reset"])


class ServiceWorkerTestCase(TestCase):
    def test_service_worker_caches_only_shell(self):
        response = self.client.get("/sw.js")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Service-Worker-Allowed"], "/")
        body = response.content.decode()
        self.assertIn("/offline/", body)
        self.assertNotIn("/api/", body)
        self.assertIn("no-cache", response["Cache-Control"])

    def test_offline_page_has_no_household_data(self):
        user = get_user_model().objects.create_superuser("o", password="pw")
        models.Child.objects.create(first_name="Secretname", birth_date="2025-01-01")
        self.client.force_login(user)
        response = self.client.get("/offline/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Secretname")
        self.assertNotContains(response, user.username + "<")
