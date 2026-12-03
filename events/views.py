# -*- coding: utf-8 -*-
import hashlib
import json

from django.contrib import messages
from django.contrib.staticfiles.storage import staticfiles_storage
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.utils.translation import gettext as _
from django.views import View
from django.views.decorators.cache import never_cache

from babybuddy import VERSION
from babybuddy.mixins import LoginRequiredMixin
from events import sync
from events.models import SyncOperation

#: The application shell cached for offline use. Only static files and the
#: offline page, which holds no household data, are ever cached.
SHELL_ASSETS = [
    "babybuddy/css/app.css",
    "babybuddy/js/vendor.js",
    "babybuddy/js/app.js",
    "babybuddy/font/babybuddy.woff2",
    "babybuddy/logo/icon-brand.png",
    "babybuddy/root/favicon.svg",
]


def shell_urls():
    urls = []
    for asset in SHELL_ASSETS:
        try:
            urls.append(staticfiles_storage.url(asset))
        except ValueError:  # pragma: no cover - missing from the manifest
            continue
    return urls


@never_cache
def service_worker(request):
    assets = shell_urls()
    version = hashlib.sha256(("|".join([VERSION] + assets)).encode()).hexdigest()[:12]
    body = render_to_string(
        "events/sw.js",
        {"assets_json": json.dumps(assets), "version": version},
        request=request,
    )
    response = HttpResponse(body, content_type="application/javascript")
    response["Service-Worker-Allowed"] = "/"
    return response


def offline(request):
    """Shown by the service worker when a page cannot be loaded."""
    return render(request, "events/offline.html")


class ReviewOffline(LoginRequiredMixin, View):
    """Offline changes the server would not apply automatically."""

    def get(self, request):
        operations = SyncOperation.objects.filter(
            user=request.user, status__in=["conflict", "rejected"]
        ).order_by("-received")[:100]
        return render(request, "events/review.html", {"operations": operations})

    def post(self, request):
        operation = get_object_or_404(
            SyncOperation,
            pk=request.POST.get("op_id"),
            user=request.user,
            status__in=["conflict", "rejected"],
        )
        apply = request.POST.get("decision") == "apply"
        result = sync.resolve(request, operation, apply)
        if result.status == "applied":
            messages.success(request, _("Saved."))
        elif result.status == "discarded":
            messages.info(request, _("Discarded."))
        else:
            messages.error(request, _("This change could not be saved."))
        return redirect("events:review")
