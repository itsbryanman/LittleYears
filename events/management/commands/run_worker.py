# -*- coding: utf-8 -*-
from django.core.management.base import BaseCommand

from events import worker


class Command(BaseCommand):
    help = (
        "Run background work: webhook delivery, reminders, routines and "
        "optional integrations. Keep one instance running next to the web "
        "server."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--once",
            action="store_true",
            help="Run every registered task once and exit (useful from cron).",
        )
        parser.add_argument(
            "--only",
            action="append",
            metavar="TASK",
            help="Restrict to the named task. May be given more than once.",
        )
        parser.add_argument(
            "--list", action="store_true", help="List registered tasks and exit."
        )

    def handle(self, *args, **options):
        registered = worker.tasks()
        if options["list"]:
            for name, task in sorted(registered.items()):
                self.stdout.write("{:<24} every {:g}s".format(name, task.every))
            return
        only = set(options["only"] or [])
        unknown = only - set(registered)
        if unknown:
            self.stderr.write("Unknown task(s): {}".format(", ".join(sorted(unknown))))
            return
        if options["once"]:
            for name in worker.run_due(only=only or None, clock=lambda: float("inf")):
                self.stdout.write("Ran {}".format(name))
            return
        self.stdout.write("Worker started with {} task(s).".format(len(registered)))
        self.stdout.flush()
        try:
            worker.run_forever(only=only or None)
        except KeyboardInterrupt:
            pass
