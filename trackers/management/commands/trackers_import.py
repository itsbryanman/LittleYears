# -*- coding: utf-8 -*-
import json

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from trackers import portable


class Command(BaseCommand):
    help = "Import custom trackers from a trackers_export file. Safe to repeat."

    def add_arguments(self, parser):
        parser.add_argument("file")
        parser.add_argument(
            "--dry-run", action="store_true", help="Validate only; change nothing."
        )

    def handle(self, *args, **options):
        try:
            with open(options["file"], encoding="utf-8") as handle:
                data = json.load(handle)
            report = portable.import_data(data, dry_run=options["dry_run"])
        except (OSError, ValueError, ValidationError) as error:
            raise CommandError(str(error))
        for message in report.errors:
            self.stderr.write(message)
        if report.errors:
            raise CommandError("Nothing was imported because of the errors above.")
        prefix = "Would import" if options["dry_run"] else "Imported"
        self.stdout.write(
            "{}: {} tracker(s), {} revision(s), {} entr(ies); {} already present.".format(
                prefix,
                report.definitions_created,
                report.revisions_created,
                report.entries_created,
                report.entries_skipped,
            )
        )
