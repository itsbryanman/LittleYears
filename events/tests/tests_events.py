# -*- coding: utf-8 -*-
import datetime

from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from core import models
from events import dispatch, tracking
from events.context import acting
from events.models import ChangeRecord, Job, OutboxEvent


class TrackingTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_superuser("owner", password="pw")
        cls.child = models.Child.objects.create(
            first_name="Sam", birth_date="2025-01-01"
        )

    def test_web_create_records_actor_and_source(self):
        self.client.force_login(self.user)
        self.client.post(
            reverse("core:note-add"),
            {
                "child": self.child.pk,
                "note": "Napped well",
                "time": timezone.localtime().strftime("%Y-%m-%d %H:%M:%S"),
            },
        )
        note = models.Note.objects.get()
        first, last = tracking.provenance(note)
        self.assertEqual(first.op, "create")
        self.assertEqual(first.actor, self.user)
        self.assertEqual(first.source, "web")
        self.assertEqual(first.child_id, self.child.pk)
        event = OutboxEvent.objects.get(type="note.created")
        self.assertEqual(event.payload["object_id"], str(note.pk))
        # Only identifiers go into the outbox, never contents.
        self.assertNotIn("Napped", str(event.payload))

    def test_api_token_actor_is_resolved(self):
        api = APIClient()
        api.force_authenticate(self.user)
        response = api.post(
            "/api/notes/",
            {"child": self.child.pk, "note": "x"},
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        record = ChangeRecord.objects.filter(model="core.note").get()
        self.assertEqual(record.source, "api")
        self.assertEqual(record.actor, self.user)

    def test_delete_leaves_tombstone(self):
        note = models.Note.objects.create(child=self.child, note="x")
        pk = note.pk
        note.delete()
        ops = list(
            ChangeRecord.objects.filter(
                model="core.note", object_id=str(pk)
            ).values_list("op", flat=True)
        )
        self.assertEqual(ops, ["create", "delete"])


class OutboxTestCase(TestCase):
    def setUp(self):
        self._saved = list(dispatch._subscribers)
        dispatch._subscribers.clear()

    def tearDown(self):
        dispatch._subscribers[:] = self._saved

    def test_processes_once_and_sets_depth(self):
        seen = []
        dispatch.subscribe(lambda event: seen.append(event.type))
        tracking.emit("thing.happened", child_id=None, value=1)
        self.assertEqual(dispatch.process_outbox(), 1)
        self.assertEqual(dispatch.process_outbox(), 0)
        self.assertEqual(seen, ["thing.happened"])

    def test_failure_backs_off_and_retries(self):
        calls = []

        def flaky(event):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("down")

        dispatch.subscribe(flaky)
        event = tracking.emit("thing.happened")
        now = timezone.now()
        self.assertEqual(dispatch.process_outbox(now=now), 0)
        event.refresh_from_db()
        self.assertEqual(event.attempts, 1)
        self.assertIsNone(event.processed_at)
        self.assertEqual(dispatch.process_outbox(now=now), 0)  # not yet due
        later = now + datetime.timedelta(minutes=2)
        self.assertEqual(dispatch.process_outbox(now=later), 1)

    def test_events_from_handlers_inherit_depth(self):
        def chain(event):
            if event.type == "a":
                tracking.emit("b")

        dispatch.subscribe(chain)
        tracking.emit("a")
        dispatch.process_outbox()
        self.assertEqual(OutboxEvent.objects.get(type="b").depth, 1)

    def test_rolled_back_transaction_leaves_no_event(self):
        try:
            with transaction.atomic():
                tracking.emit("ghost")
                raise RuntimeError
        except RuntimeError:
            pass
        self.assertFalse(OutboxEvent.objects.filter(type="ghost").exists())


class JobTestCase(TestCase):
    def setUp(self):
        self._saved = dict(dispatch._job_handlers)

    def tearDown(self):
        dispatch._job_handlers.clear()
        dispatch._job_handlers.update(self._saved)

    def test_schedule_is_idempotent(self):
        now = timezone.now()
        job, created = dispatch.schedule("x", now, "key-1")
        again, created_again = dispatch.schedule("x", now, "key-1")
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(job.pk, again.pk)

    def test_runs_due_jobs_only(self):
        ran = []
        dispatch.register_job(
            "x", lambda job: ran.append(job.payload["n"]) or {"ok": 1}
        )
        now = timezone.now()
        dispatch.schedule("x", now, "due", {"n": 1})
        dispatch.schedule("x", now + datetime.timedelta(hours=1), "later", {"n": 2})
        self.assertEqual(dispatch.run_jobs(now=now), 1)
        self.assertEqual(ran, [1])
        job = Job.objects.get(idempotency_key="due")
        self.assertEqual(job.status, Job.DONE)
        self.assertEqual(job.result, {"ok": 1})

    def test_retry_then_fail(self):
        def broken(job):
            raise RuntimeError("nope")

        dispatch.register_job("x", broken)
        now = timezone.now()
        dispatch.schedule("x", now, "k", max_attempts=2)
        dispatch.run_jobs(now=now)
        job = Job.objects.get()
        self.assertEqual((job.status, job.attempts), (Job.PENDING, 1))
        dispatch.run_jobs(now=now + datetime.timedelta(hours=1))
        job.refresh_from_db()
        self.assertEqual((job.status, job.attempts), (Job.FAILED, 2))
        self.assertEqual(job.last_error, "nope")

    def test_stale_running_job_recovered_after_restart(self):
        dispatch.register_job("x", lambda job: None)
        now = timezone.now()
        job, _ = dispatch.schedule("x", now, "k")
        Job.objects.filter(pk=job.pk).update(
            status=Job.RUNNING, locked_until=now - datetime.timedelta(seconds=1)
        )
        self.assertEqual(dispatch.run_jobs(now=now), 1)

    def test_cancel(self):
        now = timezone.now()
        dispatch.schedule("x", now, "k")
        self.assertEqual(dispatch.cancel("k"), 1)
        self.assertEqual(dispatch.run_jobs(now=now), 0)

    def test_unknown_kind_fails(self):
        now = timezone.now()
        dispatch.schedule("unregistered", now, "k")
        dispatch.run_jobs(now=now)
        self.assertEqual(Job.objects.get().status, Job.FAILED)

    def test_prune(self):
        old = timezone.now() - datetime.timedelta(days=40)
        event = tracking.emit("old")
        OutboxEvent.objects.filter(pk=event.pk).update(processed_at=old)
        self.assertEqual(dispatch.prune(), 1)


class ActingContextTestCase(TestCase):
    def test_nested_context_resets(self):
        from events.context import current_depth, current_source

        with acting(source="automation", depth=3):
            self.assertEqual(current_source(), "automation")
            self.assertEqual(current_depth(), 3)
        self.assertEqual(current_depth(), 0)
