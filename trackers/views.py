# -*- coding: utf-8 -*-
import mimetypes

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views import View

from babybuddy.mixins import PermissionRequiredMixin
from family import uploads
from family.scope import can_view_media, visible_children
from trackers import charts
from trackers.access import (
    merge_hidden_children,
    visible_definitions,
    visible_entries,
)
from trackers.forms import DefinitionForm, EntryForm, FieldFormSet, initial_fields
from trackers.models import TrackerDefinition, TrackerEntry


class TrackerList(PermissionRequiredMixin, View):
    permission_required = ("trackers.view_trackerdefinition",)

    def get(self, request):
        entries = visible_entries(request.user)
        counts = dict(
            entries.values_list("definition").annotate(n=Count("id")).order_by()
        )
        definitions = list(
            visible_definitions(request.user).order_by("archived", "name")
        )
        for definition in definitions:
            definition.entry_count = counts.get(definition.pk, 0)
        return render(
            request, "trackers/tracker_list.html", {"definitions": definitions}
        )


class TrackerEdit(PermissionRequiredMixin, View):
    """Create a tracker, or change one (which adds a schema revision)."""

    template_name = "trackers/tracker_form.html"

    def get_permission_required(self):
        if "slug" in self.kwargs:
            return ("trackers.change_trackerdefinition",)
        return ("trackers.add_trackerdefinition",)

    def get_definition(self):
        if "slug" not in self.kwargs:
            return None
        return get_object_or_404(
            visible_definitions(self.request.user), slug=self.kwargs["slug"]
        )

    def known_types(self, definition):
        known = {}
        if definition is not None:
            for revision in definition.revisions.all():
                for field in revision.fields:
                    known.setdefault(field["key"], field["type"])
        return known

    def get(self, request, slug=None):
        definition = self.get_definition()
        form = DefinitionForm(instance=definition, user=request.user)
        formset = FieldFormSet(
            prefix="fields",
            initial=initial_fields(definition.current if definition else None),
            known_types=self.known_types(definition),
        )
        return render(
            request,
            self.template_name,
            {"form": form, "formset": formset, "definition": definition},
        )

    def post(self, request, slug=None):
        definition = self.get_definition()
        form = DefinitionForm(request.POST, instance=definition, user=request.user)
        formset = FieldFormSet(
            request.POST, prefix="fields", known_types=self.known_types(definition)
        )
        if form.is_valid() and formset.is_valid():
            try:
                with transaction.atomic():
                    # Captured before saving: the form only offers visible
                    # children and would otherwise drop the rest.
                    hidden = (
                        merge_hidden_children(request.user, definition, [])
                        if definition is not None
                        else []
                    )
                    saved = form.save(commit=False)
                    if definition is None:
                        saved.created_by = request.user
                    saved.save()
                    form.save_m2m()
                    if hidden:
                        saved.children.add(*hidden)
                    saved.add_revision(formset.schema(), user=request.user)
            except ValidationError as error:
                form.add_error(None, error)
            else:
                messages.success(
                    request, _("Tracker “%(name)s” saved.") % {"name": saved.name}
                )
                return redirect("trackers:detail", slug=saved.slug)
        return render(
            request,
            self.template_name,
            {"form": form, "formset": formset, "definition": definition},
        )


class TrackerDetail(PermissionRequiredMixin, View):
    permission_required = ("trackers.view_trackerentry",)

    def get(self, request, slug):
        definition = get_object_or_404(visible_definitions(request.user), slug=slug)
        entries = visible_entries(
            request.user,
            definition.entries.select_related("child", "revision", "created_by"),
        )
        children = visible_children(request.user)
        child = None
        if request.GET.get("child"):
            child = get_object_or_404(children, slug=request.GET["child"])
            entries = entries.filter(child=child)
        page = Paginator(entries.order_by("-time"), 50).get_page(
            request.GET.get("page")
        )
        chart_html = charts.render(definition, entries)
        return render(
            request,
            "trackers/tracker_detail.html",
            {
                "definition": definition,
                "page_obj": page,
                "entries": page.object_list,
                "is_paginated": page.has_other_pages(),
                "children": children,
                "child": child,
                "chart_html": chart_html,
                "can_log": not definition.archived
                and request.user.has_perm("trackers.add_trackerentry"),
            },
        )


class EntryEdit(PermissionRequiredMixin, View):
    template_name = "trackers/entry_form.html"

    def get_permission_required(self):
        if "pk" in self.kwargs:
            return ("trackers.change_trackerentry",)
        return ("trackers.add_trackerentry",)

    def resolve(self):
        user = self.request.user
        if "pk" in self.kwargs:
            entry = get_object_or_404(
                visible_entries(
                    user, TrackerEntry.objects.select_related("definition")
                ),
                pk=self.kwargs["pk"],
            )
            return entry.definition, entry.revision, entry
        definition = get_object_or_404(
            visible_definitions(user).filter(archived=False), slug=self.kwargs["slug"]
        )
        revision = definition.current
        if revision is None:
            raise Http404
        return definition, revision, None

    def make_form(self, data=None, files=None):
        definition, revision, entry = self.resolve()
        initial = {}
        if data is None and self.request.GET.get("child"):
            initial["child"] = (
                visible_children(self.request.user)
                .filter(slug=self.request.GET["child"])
                .first()
            )
        return EntryForm(
            data,
            files,
            definition=definition,
            revision=revision,
            user=self.request.user,
            instance=entry,
            initial=initial,
        )

    def get(self, request, **kwargs):
        form = self.make_form()
        return render(request, self.template_name, {"form": form})

    def post(self, request, **kwargs):
        form = self.make_form(request.POST, request.FILES)
        if not form.is_valid():
            return render(request, self.template_name, {"form": form})
        data = form.cleaned_data
        entry = form.instance or TrackerEntry(
            definition=form.definition, revision=form.revision, created_by=request.user
        )
        if not form.definition.available_for(data["child"]) and form.instance is None:
            form.add_error("child", _("This tracker is not used for that child."))
            return render(request, self.template_name, {"form": form})
        old_attachment = None
        upload = data.get("attachment")
        try:
            with transaction.atomic():
                entry.child = data["child"]
                entry.time = data["time"]
                entry.values = data["values"]
                if upload:
                    stored, content_type, _size = uploads.save_private(
                        upload, "trackers/{}".format(form.definition.slug)
                    )
                    old_attachment = entry.attachment
                    entry.attachment, entry.attachment_type = stored, content_type
                entry.full_clean(
                    exclude=["definition", "revision", "child", "created_by"]
                )
                entry.save()
        except ValidationError as error:
            form.add_error("attachment" if upload else None, error)
            return render(request, self.template_name, {"form": form})
        if old_attachment:
            uploads.delete_private(old_attachment)
        messages.success(request, _("%(name)s saved.") % {"name": form.definition.name})
        return redirect("trackers:detail", slug=form.definition.slug)


class EntryDelete(PermissionRequiredMixin, View):
    permission_required = ("trackers.delete_trackerentry",)

    def get_entry(self, pk):
        return get_object_or_404(
            visible_entries(
                self.request.user, TrackerEntry.objects.select_related("definition")
            ),
            pk=pk,
        )

    def get(self, request, pk):
        return render(
            request, "trackers/entry_confirm_delete.html", {"entry": self.get_entry(pk)}
        )

    def post(self, request, pk):
        entry = self.get_entry(pk)
        slug, attachment = entry.definition.slug, entry.attachment
        entry.delete()
        transaction.on_commit(lambda: uploads.delete_private(attachment))
        messages.success(request, _("Entry deleted."))
        return redirect("trackers:detail", slug=slug)


class EntryAttachment(PermissionRequiredMixin, View):
    permission_required = ("trackers.view_trackerentry",)

    def get(self, request, pk):
        entry = get_object_or_404(visible_entries(request.user), pk=pk)
        if not entry.attachment or not can_view_media(request.user):
            raise Http404
        try:
            handle = uploads.open_private(entry.attachment)
        except (FileNotFoundError, Exception):
            raise Http404
        content_type = (
            entry.attachment_type or mimetypes.guess_type(entry.attachment)[0]
        )
        response = FileResponse(
            handle, content_type=content_type or "application/octet-stream"
        )
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Security-Policy"] = "default-src 'none'; sandbox"
        if not (content_type or "").startswith("image/"):
            response["Content-Disposition"] = "attachment"
        return response


def entry_url(entry):
    return reverse("trackers:entry-update", args=[entry.pk])
