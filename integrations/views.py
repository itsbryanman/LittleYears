# -*- coding: utf-8 -*-
from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views import View

from babybuddy.mixins import LoginRequiredMixin, StaffOnlyMixin
from family.models import audit
from integrations import registry, secrets
from integrations.forms import ConfigForm
from integrations.models import redact


class Status(LoginRequiredMixin, StaffOnlyMixin, View):
    def get(self, request):
        rows = []
        for provider in registry.all_providers():
            rows.append({"provider": provider, "config": provider.config()})
        return render(
            request,
            "integrations/status.html",
            {"rows": rows, "key_source": secrets.key_source()},
        )


class Configure(LoginRequiredMixin, StaffOnlyMixin, View):
    def get_provider(self, slug):
        provider = registry.get(slug)
        if provider is None:
            raise Http404
        return provider

    def get(self, request, slug):
        provider = self.get_provider(slug)
        config = provider.config()
        form = ConfigForm(provider=provider, config=config)
        return render(
            request,
            "integrations/configure.html",
            {"provider": provider, "config": config, "form": form},
        )

    def post(self, request, slug):
        provider = self.get_provider(slug)
        config = provider.config()
        if request.POST.get("action") == "test":
            try:
                message = provider.test(config)
            except NotImplementedError:
                messages.info(request, _("This integration has no connection test."))
            except Exception as error:
                config.record_failure(error)
                messages.error(request, _("Test failed: %(e)s") % {"e": redact(error)})
            else:
                config.record_success()
                messages.success(request, message)
            return redirect("integrations:configure", slug=slug)
        form = ConfigForm(request.POST, provider=provider, config=config)
        if not form.is_valid():
            return render(
                request,
                "integrations/configure.html",
                {"provider": provider, "config": config, "form": form},
            )
        was_enabled = config.enabled
        config.enabled = form.cleaned_data["enabled"]
        config.allow_local_network = form.cleaned_data["allow_local_network"]
        config.settings = form.settings_data()
        if form.cleaned_data.get("clear_secret"):
            config.set_secret("")
        elif form.cleaned_data.get("secret"):
            config.set_secret(form.cleaned_data["secret"])
        if config.enabled and not was_enabled:
            config.next_retry = None
            config.failures = 0
        config.save()
        audit(
            "integration.changed",
            request=request,
            target=provider.slug,
            enabled=config.enabled,
            allow_local=config.allow_local_network,
        )
        messages.success(request, _("%(name)s saved.") % {"name": provider.name})
        return redirect("integrations:status")
