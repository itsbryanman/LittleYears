# -*- coding: utf-8 -*-
import datetime
import io
import json
import shutil
import tempfile

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient

from core.models import Child
from events.models import OutboxEvent
from trackers import portable
from trackers import schema as s
from trackers.models import TrackerDefinition, TrackerEntry

PRIVATE = tempfile.mkdtemp()

READING = [
    {"label": "Book", "type": "text", "required": True},
    {
        "label": "Pages",
        "type": "number",
        "unit": "pages",
        "min": 0,
        "max": 500,
        "chart": True,
    },
    {"label": "Enjoyed", "type": "rating"},
    {"label": "Read by", "type": "choice", "choices": "Mum, Dad, Grandma"},
]


class SchemaTestCase(TestCase):
    def test_normalises_keys_and_choices(self):
        fields = s.validate_schema(READING)
        self.assertEqual(
            [f["key"] for f in fields], ["book", "pages", "enjoyed", "read_by"]
        )
        self.assertEqual(fields[3]["choices"], ["Mum", "Dad", "Grandma"])
        self.assertEqual(fields[1]["min"], "0")
        self.assertTrue(fields[1]["chart"])

    def test_rejects_bad_schemas(self):
        bad = [
            [],
            "nope",
            [{"label": "x", "type": "python"}],
            [{"label": "", "type": "text"}],
            [{"label": "a", "type": "text"}, {"label": "a", "type": "text"}],
            [{"label": "x", "type": "choice"}],
            [{"label": "x", "type": "number", "min": 5, "max": 1}],
            [{"label": "x", "type": "text", "code": "import os"}],
            [{"key": "Bad Key!", "label": "x", "type": "text"}],
            [{"label": "x", "type": "text"}] * 31,
        ]
        for fields in bad:
            with self.assertRaises(ValidationError, msg=fields):
                s.validate_schema(fields)

    def test_key_type_cannot_change_and_dropped_fields_are_retired(self):
        first = s.validate_schema(READING)
        with self.assertRaises(ValidationError):
            s.validate_schema(
                [{"key": "pages", "label": "Pages", "type": "text"}], [first]
            )
        second = s.validate_schema(
            [{"key": "book", "label": "Title", "type": "text"}], [first]
        )
        keys = {f["key"]: f for f in second}
        self.assertEqual(keys["book"]["label"], "Title")
        self.assertTrue(keys["pages"]["retired"])
        self.assertEqual(keys["pages"]["label"], "Pages")

    def test_values(self):
        fields = s.validate_schema(READING)
        cleaned = s.validate_values(
            fields,
            {
                "book": " Owl Babies ",
                "pages": "12.50",
                "enjoyed": "5",
                "read_by": "Dad",
            },
        )
        self.assertEqual(
            cleaned,
            {"book": "Owl Babies", "pages": "12.5", "enjoyed": 5, "read_by": "Dad"},
        )
        self.assertEqual(
            s.validate_values(fields, {"book": "x", "pages": "100"})["pages"], "100"
        )
        for values in (
            {},
            {"book": "x", "pages": "-1"},
            {"book": "x", "pages": "nan"},
            {"book": "x", "enjoyed": 6},
            {"book": "x", "read_by": "Stranger"},
            {"book": "x", "unknown": 1},
            {"book": "x" * 600},
        ):
            with self.assertRaises(ValidationError, msg=values):
                s.validate_values(fields, values)

    def test_retired_field_accepts_no_new_values(self):
        first = s.validate_schema(READING)
        second = s.validate_schema(
            [{"key": "book", "label": "Book", "type": "text"}], [first]
        )
        with self.assertRaises(ValidationError):
            s.validate_values(second, {"book": "x", "pages": "3"})

    def test_other_types(self):
        fields = s.validate_schema(
            [
                {"label": "Done", "type": "checkbox"},
                {"label": "Length", "type": "duration"},
                {"label": "Tags", "type": "multichoice", "choices": ["a", "b", "c"]},
                {"label": "When", "type": "datetime"},
            ]
        )
        cleaned = s.validate_values(
            fields,
            {
                "done": "on",
                "length": "PT1H",
                "tags": ["c", "a"],
                "when": "2026-01-01T10:00:00+00:00",
            },
        )
        self.assertEqual(cleaned["done"], True)
        self.assertEqual(cleaned["length"], 3600)
        self.assertEqual(cleaned["tags"], ["a", "c"])
        self.assertEqual(s.display_value(fields[1], 3725), "1:02:05")


class TrackerFixture:
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.owner = User.objects.create_superuser("owner", password="pw")
        cls.alex = Child.objects.create(first_name="Alex", birth_date="2025-01-01")
        cls.bo = Child.objects.create(first_name="Bo", birth_date="2024-01-01")
        cls.reading = TrackerDefinition.objects.create(name="Reading", quick_log=True)
        cls.reading.add_revision(READING, user=cls.owner)
        cls.caregiver = User.objects.create_user("carer", password="pw")
        cls.caregiver.groups.add(Group.objects.get(name="caregiver"))
        m = cls.caregiver.membership
        m.all_children = False
        m.save()
        m.children.set([cls.alex])


class RevisionTestCase(TrackerFixture, TestCase):
    def test_unchanged_schema_adds_no_revision(self):
        self.reading.add_revision(READING)
        self.assertEqual(self.reading.revisions.count(), 1)

    def test_old_entries_keep_their_revision_and_labels(self):
        entry = TrackerEntry.objects.create(
            definition=self.reading,
            revision=self.reading.current,
            child=self.alex,
            values={"book": "Owl Babies", "pages": "10"},
        )
        self.reading.add_revision([{"key": "book", "label": "Title", "type": "text"}])
        entry.refresh_from_db()
        self.assertEqual(entry.revision.number, 1)
        self.assertIn(("Pages", "10 pages"), entry.display())
        self.assertEqual(self.reading.current.number, 2)


@override_settings(PRIVATE_MEDIA_ROOT=PRIVATE)
class TrackerWebTestCase(TrackerFixture, TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(PRIVATE, ignore_errors=True)

    def test_create_tracker_through_form(self):
        self.client.force_login(self.owner)
        data = {
            "name": "Baths",
            "category": "other",
            "icon": "note",
            "fields-TOTAL_FORMS": "3",
            "fields-INITIAL_FORMS": "0",
            "fields-MIN_NUM_FORMS": "0",
            "fields-MAX_NUM_FORMS": "30",
            "fields-0-label": "Water temperature",
            "fields-0-type": "number",
            "fields-0-unit": "°C",
            "fields-1-label": "Hair washed",
            "fields-1-type": "checkbox",
        }
        response = self.client.post(reverse("trackers:add"), data)
        definition = TrackerDefinition.objects.get(name="Baths")
        self.assertRedirects(
            response, reverse("trackers:detail", args=[definition.slug])
        )
        self.assertEqual(
            [f["key"] for f in definition.current.fields],
            ["water_temperature", "hair_washed"],
        )

    def test_edit_keeps_type_locked(self):
        self.client.force_login(self.owner)
        url = reverse("trackers:edit", args=[self.reading.slug])
        page = self.client.get(url)
        formset = page.context["formset"]
        self.assertTrue(formset.forms[1].fields["type"].disabled)

    def test_log_entry_and_history(self):
        self.client.force_login(self.caregiver)
        url = reverse("trackers:entry-add", args=[self.reading.slug])
        time = timezone.localtime().strftime("%Y-%m-%dT%H:%M")
        response = self.client.post(
            url,
            {
                "child": self.alex.pk,
                "time": time,
                "v_book": "Owl Babies",
                "v_pages": "12",
            },
        )
        self.assertRedirects(
            response, reverse("trackers:detail", args=[self.reading.slug])
        )
        entry = TrackerEntry.objects.get()
        self.assertEqual(entry.values, {"book": "Owl Babies", "pages": "12"})
        self.assertTrue(OutboxEvent.objects.filter(type="tracker.created").exists())
        history = self.client.get(
            reverse("dashboard:history") + "?category=tracker:" + self.reading.slug
        )
        self.assertEqual(len(history.context["events"]), 1)
        today = self.client.get(reverse("dashboard:today"))
        self.assertContains(
            today, reverse("trackers:entry-add", args=[self.reading.slug])
        )

    def test_required_and_scope_validation(self):
        self.client.force_login(self.caregiver)
        url = reverse("trackers:entry-add", args=[self.reading.slug])
        time = timezone.localtime().strftime("%Y-%m-%dT%H:%M")
        response = self.client.post(url, {"child": self.alex.pk, "time": time})
        self.assertIn("v_book", response.context["form"].errors)
        response = self.client.post(
            url, {"child": self.bo.pk, "time": time, "v_book": "x"}
        )
        self.assertIn("child", response.context["form"].errors)
        self.assertFalse(TrackerEntry.objects.exists())

    def test_tracker_limited_to_child(self):
        self.reading.children.set([self.bo])
        self.client.force_login(self.owner)
        url = reverse("trackers:entry-add", args=[self.reading.slug])
        time = timezone.localtime().strftime("%Y-%m-%dT%H:%M")
        response = self.client.post(
            url, {"child": self.alex.pk, "time": time, "v_book": "x"}
        )
        self.assertIn("child", response.context["form"].errors)

    def test_private_attachment(self):
        buffer = io.BytesIO()
        Image.new("RGB", (4, 4)).save(buffer, "PNG")
        self.client.force_login(self.owner)
        url = reverse("trackers:entry-add", args=[self.reading.slug])
        time = timezone.localtime().strftime("%Y-%m-%dT%H:%M")
        self.client.post(
            url,
            {
                "child": self.alex.pk,
                "time": time,
                "v_book": "x",
                "attachment": SimpleUploadedFile(
                    "../../etc/passwd.png", buffer.getvalue()
                ),
            },
        )
        entry = TrackerEntry.objects.get()
        self.assertTrue(entry.attachment.startswith("trackers/reading/"))
        self.assertNotIn("passwd", entry.attachment)
        response = self.client.get(
            reverse("trackers:entry-attachment", args=[entry.pk])
        )
        self.assertEqual(response["Content-Type"], "image/png")
        b"".join(response.streaming_content)
        self.client.force_login(self.caregiver)
        response = self.client.get(
            reverse("trackers:entry-attachment", args=[entry.pk])
        )
        self.assertEqual(response.status_code, 200)
        b"".join(response.streaming_content)

    def test_rejects_disguised_upload(self):
        self.client.force_login(self.owner)
        url = reverse("trackers:entry-add", args=[self.reading.slug])
        time = timezone.localtime().strftime("%Y-%m-%dT%H:%M")
        response = self.client.post(
            url,
            {
                "child": self.alex.pk,
                "time": time,
                "v_book": "x",
                "attachment": SimpleUploadedFile(
                    "photo.png", b"<script>alert(1)</script>"
                ),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(TrackerEntry.objects.exists())

    def test_hidden_child_entries_are_404(self):
        entry = TrackerEntry.objects.create(
            definition=self.reading,
            revision=self.reading.current,
            child=self.bo,
            values={"book": "x"},
        )
        self.client.force_login(self.caregiver)
        self.assertEqual(
            self.client.get(
                reverse("trackers:entry-update", args=[entry.pk])
            ).status_code,
            404,
        )
        page = self.client.get(reverse("trackers:detail", args=[self.reading.slug]))
        self.assertEqual(list(page.context["entries"]), [])


class TrackerApiTestCase(TrackerFixture, TestCase):
    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.caregiver)

    def test_create_entry_is_idempotent_with_client_id(self):
        payload = {
            "id": "3f2a9c1e-5b6d-4e7f-8a9b-0c1d2e3f4a5b",
            "definition": self.reading.slug,
            "child": self.alex.pk,
            "time": timezone.now().isoformat(),
            "values": {"book": "Owl Babies"},
        }
        first = self.api.post("/api/v2/tracker-entries/", payload, format="json")
        self.assertEqual(first.status_code, 201, first.content)
        again = self.api.post("/api/v2/tracker-entries/", payload, format="json")
        self.assertEqual(again.status_code, 200)
        self.assertEqual(TrackerEntry.objects.count(), 1)

    def test_validation_and_scope(self):
        bad = self.api.post(
            "/api/v2/tracker-entries/",
            {
                "definition": self.reading.slug,
                "child": self.alex.pk,
                "values": {"pages": 3},
            },
            format="json",
        )
        self.assertEqual(bad.status_code, 400)
        self.assertIn("values", bad.json())
        hidden = self.api.post(
            "/api/v2/tracker-entries/",
            {
                "definition": self.reading.slug,
                "child": self.bo.pk,
                "values": {"book": "x"},
            },
            format="json",
        )
        self.assertEqual(hidden.status_code, 400)
        self.assertIn("child", hidden.json())

    def test_caregiver_cannot_define_trackers(self):
        response = self.api.post(
            "/api/v2/tracker-definitions/",
            {"name": "X", "fields": [{"label": "a", "type": "text"}]},
            format="json",
        )
        self.assertEqual(response.status_code, 403)

    def test_owner_defines_and_revises(self):
        api = APIClient()
        api.force_authenticate(self.owner)
        response = api.post(
            "/api/v2/tracker-definitions/",
            {
                "name": "Outdoor time",
                "fields": [{"label": "Minutes", "type": "duration"}],
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        slug = response.json()["slug"]
        response = api.patch(
            "/api/v2/tracker-definitions/{}/".format(slug),
            {
                "fields": [
                    {"key": "minutes", "label": "Time outside", "type": "duration"}
                ]
            },
            format="json",
        )
        self.assertEqual(response.json()["revision"]["number"], 2)
        response = api.patch(
            "/api/v2/tracker-definitions/{}/".format(slug),
            {"fields": [{"key": "minutes", "label": "x", "type": "text"}]},
            format="json",
        )
        self.assertEqual(response.status_code, 400)


class PortableTestCase(TrackerFixture, TestCase):
    def test_export_is_deterministic_and_import_idempotent(self):
        TrackerEntry.objects.create(
            definition=self.reading,
            revision=self.reading.current,
            child=self.alex,
            time=timezone.now() - datetime.timedelta(hours=1),
            values={"book": "Owl Babies", "pages": "10"},
        )
        first = portable.dumps(portable.export_data())
        self.assertEqual(first, portable.dumps(portable.export_data()))
        data = json.loads(first)
        report = portable.import_data(data)
        self.assertEqual((report.entries_created, report.entries_skipped), (0, 1))

        TrackerEntry.objects.all().delete()
        self.reading.revisions.all().delete()
        self.reading.delete()
        report = portable.import_data(data, dry_run=True)
        self.assertEqual(report.entries_created, 1)
        self.assertFalse(TrackerDefinition.objects.filter(slug="reading").exists())
        report = portable.import_data(data)
        self.assertEqual(report.errors, [])
        self.assertEqual(TrackerEntry.objects.get().values["book"], "Owl Babies")
        self.assertEqual(first, portable.dumps(portable.export_data()))

    def test_invalid_import_changes_nothing(self):
        data = portable.export_data()
        data["entries"] = [
            {
                "id": "3f2a9c1e-5b6d-4e7f-8a9b-0c1d2e3f4a5c",
                "definition": "reading",
                "revision": 1,
                "child": self.alex.slug,
                "time": timezone.now().isoformat(),
                "values": {"pages": "999"},
            }
        ]
        report = portable.import_data(data)
        self.assertTrue(report.errors)
        self.assertFalse(TrackerEntry.objects.exists())
        with self.assertRaises(ValidationError):
            portable.import_data({"format": "other"})


class HealthTrackerTestCase(TrackerFixture, TestCase):
    def setUp(self):
        from family import services

        self.symptoms = TrackerDefinition.objects.create(
            name="Reflux", category="health", quick_log=True
        )
        self.symptoms.add_revision([{"label": "Severity", "type": "rating"}])
        self.entry = TrackerEntry.objects.create(
            definition=self.symptoms,
            revision=self.symptoms.current,
            child=self.alex,
            values={"severity": 3},
        )
        _inv, token = services.create_invitation(
            self.owner,
            "sitter",
            "temporary",
            [self.alex],
            timezone.now() + datetime.timedelta(days=1),
        )
        self.sitter = services.redeem(token, "sitter", "a-long-password-123")
        _inv, token = services.create_invitation(
            self.owner,
            "nurse",
            "temporary",
            [self.alex],
            timezone.now() + datetime.timedelta(days=1),
            can_view_health=True,
        )
        self.nurse = services.redeem(token, "nurse", "a-long-password-123")

    def test_temporary_caregiver_cannot_see_health_trackers(self):
        self.client.force_login(self.sitter)
        page = self.client.get(reverse("trackers:list"))
        self.assertNotIn(self.symptoms, page.context["definitions"])
        self.assertIn(self.reading, page.context["definitions"])
        self.assertEqual(
            self.client.get(reverse("trackers:detail", args=["reflux"])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("trackers:entry-add", args=["reflux"])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(
                reverse("trackers:entry-update", args=[self.entry.pk])
            ).status_code,
            404,
        )
        history = self.client.get(reverse("dashboard:history"))
        self.assertFalse(
            [
                e
                for e in history.context["events"]
                if e["model_name"] == "tracker:reflux"
            ]
        )
        today = self.client.get(reverse("dashboard:today"))
        self.assertNotContains(today, reverse("trackers:entry-add", args=["reflux"]))
        api = APIClient()
        api.force_authenticate(self.sitter)
        self.assertEqual(
            api.get("/api/v2/tracker-definitions/reflux/").status_code, 404
        )
        self.assertEqual(api.get("/api/v2/tracker-entries/").json()["count"], 0)
        response = api.post(
            "/api/v2/tracker-entries/",
            {"definition": "reflux", "child": self.alex.pk, "values": {"severity": 1}},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        pulled = api.get("/api/v2/sync/pull/?cursor=0").json()
        self.assertNotIn(
            str(self.entry.pk), [c["object_id"] for c in pulled["changes"]]
        )

    def test_health_access_grants_health_trackers(self):
        self.client.force_login(self.nurse)
        self.assertEqual(
            self.client.get(reverse("trackers:detail", args=["reflux"])).status_code,
            200,
        )
        self.client.force_login(self.caregiver)
        self.assertEqual(
            self.client.get(reverse("trackers:detail", args=["reflux"])).status_code,
            200,
        )


class DefinitionChildrenScopeTestCase(TrackerFixture, TestCase):
    def setUp(self):
        from django.contrib.auth.models import Permission

        self.reading.children.set([self.alex, self.bo])
        self.caregiver.user_permissions.add(
            Permission.objects.get(codename="change_trackerdefinition")
        )

    def test_api_hides_and_preserves_other_children(self):
        api = APIClient()
        api.force_authenticate(self.caregiver)
        data = api.get("/api/v2/tracker-definitions/reading/").json()
        self.assertEqual(data["children"], [self.alex.pk])
        response = api.patch(
            "/api/v2/tracker-definitions/reading/",
            {"children": [self.alex.pk]},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            set(self.reading.children.values_list("pk", flat=True)),
            {self.alex.pk, self.bo.pk},
        )

    def test_web_edit_preserves_other_children(self):
        self.client.force_login(self.caregiver)
        url = reverse("trackers:edit", args=["reading"])
        page = self.client.get(url)
        formset = page.context["formset"]
        data = {
            "name": "Reading",
            "category": "other",
            "icon": "note",
            "children": [self.alex.pk],
            "fields-TOTAL_FORMS": str(formset.total_form_count()),
            "fields-INITIAL_FORMS": "0",
            "fields-MIN_NUM_FORMS": "0",
            "fields-MAX_NUM_FORMS": "30",
        }
        for i, initial in enumerate(formset.initial):
            for key, value in initial.items():
                if value not in (None, False, ""):
                    data["fields-{}-{}".format(i, key)] = value
        response = self.client.post(url, data)
        self.assertEqual(
            response.status_code,
            302,
            getattr(response, "context", {}) and response.context["form"].errors,
        )
        self.assertEqual(
            set(self.reading.children.values_list("pk", flat=True)),
            {self.alex.pk, self.bo.pk},
        )
