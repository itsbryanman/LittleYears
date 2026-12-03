# -*- coding: utf-8 -*-
import json

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

#: Apps whose rows must survive an upgrade unchanged. Counting these before
#: and after migrating is a cheap check that nothing was lost.
COUNTED_APPS = ("auth", "authtoken", "babybuddy", "core", "webhooks")


def record_counts():
    counts = {}
    for app_label in COUNTED_APPS:
        try:
            config = apps.get_app_config(app_label)
        except LookupError:
            continue
        for model in config.get_models():
            if model._meta.proxy or not model._meta.managed:
                continue
            counts[model._meta.label] = model._default_manager.count()
    return counts


class Command(BaseCommand):
    help = (
        "Check a database before or after an upgrade without changing it: "
        "reports pending and unknown migrations and per-table record counts."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--save",
            metavar="FILE",
            help="Write the record counts to FILE as JSON (run before upgrading).",
        )
        parser.add_argument(
            "--compare",
            metavar="FILE",
            help=(
                "Compare current record counts against FILE written earlier with "
                "--save. Exits with an error if any table lost rows."
            ),
        )

    def handle(self, *args, **options):
        executor = MigrationExecutor(connection)
        loader = executor.loader
        targets = loader.graph.leaf_nodes()
        pending = executor.migration_plan(targets)
        known = set(loader.graph.nodes)
        unknown = sorted(key for key in loader.applied_migrations if key not in known)

        self.stdout.write("Database engine: {}".format(connection.vendor))
        self.stdout.write("Pending migrations: {}".format(len(pending)))
        for migration, backwards in pending:
            self.stdout.write("  {}.{}".format(migration.app_label, migration.name))
        if unknown:
            self.stdout.write(
                self.style.WARNING(
                    "Applied migrations this code does not know about "
                    "(database is newer than, or diverged from, this version):"
                )
            )
            for app_label, name in unknown:
                self.stdout.write("  {}.{}".format(app_label, name))

        counts = record_counts()
        self.stdout.write("Record counts:")
        for label, count in sorted(counts.items()):
            self.stdout.write("  {:<40} {}".format(label, count))

        if options["save"]:
            with open(options["save"], "w", encoding="utf-8") as handle:
                json.dump(counts, handle, indent=2, sort_keys=True)
            self.stdout.write("Saved counts to {}".format(options["save"]))

        if options["compare"]:
            with open(options["compare"], encoding="utf-8") as handle:
                before = json.load(handle)
            lost = {
                label: (count, counts.get(label, 0))
                for label, count in before.items()
                if counts.get(label, 0) < count
            }
            if lost:
                for label, (was, now) in sorted(lost.items()):
                    self.stderr.write("{}: {} before, {} now".format(label, was, now))
                raise CommandError("Some tables have fewer rows than before.")
            self.stdout.write(self.style.SUCCESS("No table lost rows."))

        if unknown:
            raise CommandError(
                "The database has migrations this version does not know about. "
                "Do not continue; restore the backup or use a matching version."
            )
