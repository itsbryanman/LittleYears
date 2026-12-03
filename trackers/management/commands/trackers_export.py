# -*- coding: utf-8 -*-
from django.core.management.base import BaseCommand

from trackers import portable


class Command(BaseCommand):
    help = "Export custom trackers and their entries as deterministic JSON."

    def add_arguments(self, parser):
        parser.add_argument("--output", "-o", help="File to write (default: stdout).")

    def handle(self, *args, **options):
        text = portable.dumps(portable.export_data())
        if options["output"]:
            with open(options["output"], "w", encoding="utf-8") as handle:
                handle.write(text)
        else:
            self.stdout.write(text, ending="")
