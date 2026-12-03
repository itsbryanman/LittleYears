# -*- coding: utf-8 -*-
"""
Deterministic export and import of custom trackers.

The same data always produces byte-identical JSON (sorted keys, stable
ordering, UTC timestamps), so exports can be diffed and checked into a
backup. Import is idempotent: entries are matched by their UUID and existing
ones are left alone. Attachments are not part of this format.
"""

import datetime
import json

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.dateparse import parse_datetime

from core.models import Child
from trackers import schema as tracker_schema
from trackers.models import TrackerDefinition, TrackerEntry, TrackerRevision

FORMAT = "littleyears.trackers"
VERSION = 1


def export_data(definitions=None, entries=None):
    definitions = (
        definitions if definitions is not None else TrackerDefinition.objects.all()
    )
    entries = entries if entries is not None else TrackerEntry.objects.all()
    out_defs = []
    for d in definitions.order_by("slug").prefetch_related("children", "revisions"):
        out_defs.append(
            {
                "slug": d.slug,
                "name": d.name,
                "description": d.description,
                "category": d.category,
                "icon": d.icon,
                "quick_log": d.quick_log,
                "archived": d.archived,
                "children": sorted(c.slug for c in d.children.all()),
                "revisions": [
                    {"number": r.number, "fields": r.fields}
                    for r in sorted(d.revisions.all(), key=lambda r: r.number)
                ],
            }
        )
    out_entries = []
    for e in entries.select_related("definition", "revision", "child").order_by(
        "time", "id"
    ):
        out_entries.append(
            {
                "id": str(e.id),
                "definition": e.definition.slug,
                "revision": e.revision.number,
                "child": e.child.slug,
                "time": e.time.astimezone(datetime.timezone.utc).isoformat(),
                "values": e.values,
            }
        )
    return {
        "format": FORMAT,
        "version": VERSION,
        "definitions": out_defs,
        "entries": out_entries,
    }


def dumps(data):
    return json.dumps(data, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


class ImportReport:
    def __init__(self):
        self.definitions_created = 0
        self.revisions_created = 0
        self.entries_created = 0
        self.entries_skipped = 0
        self.errors = []


def import_data(data, dry_run=False, user=None):
    """
    Import an export. Runs in one transaction; with ``dry_run`` it is rolled
    back after validating everything.
    """
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise ValidationError("Not a LittleYears tracker export.")
    if data.get("version") != VERSION:
        raise ValidationError("Unsupported export version.")
    report = ImportReport()

    class DryRun(Exception):
        pass

    try:
        with transaction.atomic():
            _import(data, report, user)
            if report.errors:
                raise DryRun
            if dry_run:
                raise DryRun
    except DryRun:
        pass
    return report


def _import(data, report, user):
    children = {c.slug: c for c in Child.objects.all()}
    revisions = {}
    for raw in data.get("definitions", []):
        definition = TrackerDefinition.objects.filter(slug=raw["slug"]).first()
        if definition is None:
            definition = TrackerDefinition(
                name=raw["name"][:100],
                description=raw.get("description", "")[:255],
                category=raw.get("category", "other"),
                icon=raw.get("icon", "note"),
                quick_log=bool(raw.get("quick_log")),
                archived=bool(raw.get("archived")),
                created_by=user,
            )
            definition.slug = raw["slug"]
            definition.full_clean(exclude=["slug"])
            definition.save()
            definition.children.set(
                [children[s] for s in raw.get("children", []) if s in children]
            )
            report.definitions_created += 1
        existing = {r.number: r for r in definition.revisions.all()}
        previous = [existing[n].fields for n in sorted(existing)]
        for rev in sorted(raw.get("revisions", []), key=lambda r: r["number"]):
            if rev["number"] in existing:
                revision = existing[rev["number"]]
                if revision.fields != rev["fields"]:
                    report.errors.append(
                        "{} revision {} differs from the stored one.".format(
                            raw["slug"], rev["number"]
                        )
                    )
            else:
                fields = tracker_schema.validate_schema(rev["fields"], previous)
                revision = TrackerRevision.objects.create(
                    definition=definition, number=rev["number"], fields=fields
                )
                report.revisions_created += 1
                previous.append(fields)
            revisions[(raw["slug"], rev["number"])] = revision
    for raw in data.get("entries", []):
        if TrackerEntry.objects.filter(pk=raw["id"]).exists():
            report.entries_skipped += 1
            continue
        revision = revisions.get((raw["definition"], raw["revision"]))
        if revision is None:
            revision = TrackerRevision.objects.filter(
                definition__slug=raw["definition"], number=raw["revision"]
            ).first()
        child = children.get(raw["child"])
        time = parse_datetime(raw.get("time", ""))
        if revision is None or child is None or time is None:
            report.errors.append("Entry {} refers to unknown data.".format(raw["id"]))
            continue
        try:
            values = tracker_schema.validate_values(
                revision.fields, raw.get("values", {}), partial=True
            )
        except ValidationError as error:
            report.errors.append(
                "Entry {}: {}".format(raw["id"], "; ".join(error.messages))
            )
            continue
        TrackerEntry.objects.create(
            id=raw["id"],
            definition=revision.definition,
            revision=revision,
            child=child,
            time=time,
            values=values,
            created_by=user,
        )
        report.entries_created += 1
