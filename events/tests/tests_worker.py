# -*- coding: utf-8 -*-
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from events import worker


class WorkerTestCase(TestCase):
    def setUp(self):
        self._saved = dict(worker._registry)
        worker._registry.clear()

    def tearDown(self):
        worker._registry.clear()
        worker._registry.update(self._saved)

    def test_runs_due_tasks_and_respects_interval(self):
        calls = []
        worker.register("a", lambda now: calls.append("a"), every=10)
        clock = [100.0]
        self.assertEqual(worker.run_due(clock=lambda: clock[0]), ["a"])
        self.assertEqual(worker.run_due(clock=lambda: clock[0]), [])
        clock[0] = 111.0
        self.assertEqual(worker.run_due(clock=lambda: clock[0]), ["a"])
        self.assertEqual(calls, ["a", "a"])

    def test_failing_task_does_not_stop_others(self):
        calls = []

        def broken(now):
            raise RuntimeError("boom")

        worker.register("broken", broken, every=1)
        worker.register("ok", lambda now: calls.append(now), every=1)
        with self.assertLogs("events.worker", level="ERROR"):
            ran = worker.run_due(clock=lambda: 0.0)
        self.assertEqual(ran, ["broken", "ok"])
        self.assertEqual(len(calls), 1)

    def test_only_filter(self):
        calls = []
        worker.register("a", lambda now: calls.append("a"), every=1)
        worker.register("b", lambda now: calls.append("b"), every=1)
        worker.run_due(only={"b"}, clock=lambda: 0.0)
        self.assertEqual(calls, ["b"])


class RunWorkerCommandTestCase(TestCase):
    def test_list_includes_webhooks(self):
        out = StringIO()
        call_command("run_worker", "--list", stdout=out)
        self.assertIn("webhooks", out.getvalue())

    def test_once(self):
        out = StringIO()
        call_command("run_worker", "--once", "--only", "webhooks", stdout=out)
        self.assertIn("Ran webhooks", out.getvalue())

    def test_unknown_task(self):
        err = StringIO()
        call_command("run_worker", "--once", "--only", "nope", stderr=err)
        self.assertIn("Unknown task", err.getvalue())
