# -*- coding: utf-8 -*-
import json
import os
import tempfile
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db.migrations.recorder import MigrationRecorder
from django.test import TestCase

from core import models


class PreflightTestCase(TestCase):
    def test_reports_counts_and_no_pending(self):
        models.Child.objects.create(first_name="Sam", birth_date="2025-01-01")
        out = StringIO()
        call_command("preflight", stdout=out)
        output = out.getvalue()
        self.assertIn("Pending migrations: 0", output)
        self.assertIn("core.Child", output)

    def test_save_and_compare_detects_lost_rows(self):
        child = models.Child.objects.create(first_name="Sam", birth_date="2025-01-01")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "counts.json")
            call_command("preflight", "--save", path, stdout=StringIO())
            with open(path) as handle:
                self.assertEqual(json.load(handle)["core.Child"], 1)
            call_command("preflight", "--compare", path, stdout=StringIO())
            child.delete()
            with self.assertRaises(CommandError):
                call_command(
                    "preflight", "--compare", path, stdout=StringIO(), stderr=StringIO()
                )

    def test_unknown_migration_is_refused(self):
        MigrationRecorder.Migration.objects.create(app="core", name="9999_from_future")
        with self.assertRaises(CommandError):
            call_command("preflight", stdout=StringIO())
