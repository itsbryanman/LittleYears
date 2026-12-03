# -*- coding: utf-8 -*-
import datetime

from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.core.exceptions import ValidationError
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.generic import ListView

from babybuddy.mixins import LoginRequiredMixin, StaffOnlyMixin
from family import ratelimit, services
from family.forms import InvitationForm, MembershipForm, RedeemForm
from family.models import AuditRecord, Invitation, Membership
from family.scope import visible_children


class Household(LoginRequiredMixin, StaffOnlyMixin, View):
    template_name = "family/household.html"

    def get(self, request):
        members = (
            Membership.objects.select_related("user", "user__settings")
            .prefetch_related("children")
            .order_by("user__username")
        )
        invitations = Invitation.objects.prefetch_related("children")[:50]
        return render(
            request,
            self.template_name,
            {"members": members, "invitations": invitations},
        )


class MembershipUpdate(LoginRequiredMixin, StaffOnlyMixin, View):
    template_name = "family/membership_form.html"

    def get_membership(self, pk):
        return get_object_or_404(Membership.objects.select_related("user"), pk=pk)

    def get(self, request, pk):
        membership = self.get_membership(pk)
        form = MembershipForm(instance=membership)
        return render(
            request, self.template_name, {"form": form, "membership": membership}
        )

    def post(self, request, pk):
        membership = self.get_membership(pk)
        form = MembershipForm(request.POST, instance=membership)
        if not form.is_valid():
            return render(
                request, self.template_name, {"form": form, "membership": membership}
            )
        if membership.user.is_superuser and not form.cleaned_data["all_children"]:
            form.add_error(
                "all_children",
                _("Administrators always see every child."),
            )
            return render(
                request, self.template_name, {"form": form, "membership": membership}
            )
        services.update_membership(
            membership,
            request.user,
            request=request,
            children=form.cleaned_data["children"],
            all_children=form.cleaned_data["all_children"],
            can_view_media=form.cleaned_data["can_view_media"],
        )
        messages.success(request, _("Access updated."))
        return redirect("family:household")


@method_decorator(never_cache, name="dispatch")
class InvitationAdd(LoginRequiredMixin, StaffOnlyMixin, View):
    template_name = "family/invitation_form.html"

    def form(self, data=None):
        return InvitationForm(data, children=visible_children(self.request.user))

    def get(self, request):
        return render(request, self.template_name, {"form": self.form()})

    def post(self, request):
        form = self.form(request.POST)
        if form.is_valid():
            if not ratelimit.hit("invite:{}".format(request.user.pk), 20, 3600):
                form.add_error(None, _("Too many invitations. Try again later."))
            else:
                data = form.cleaned_data
                try:
                    invitation, token = services.create_invitation(
                        created_by=request.user,
                        label=data["label"],
                        role=data["role"],
                        children=data["children"],
                        access_until=data["access_until"],
                        link_valid_for=datetime.timedelta(hours=data["link_hours"]),
                        can_view_health=data["can_view_health"],
                        can_view_media=data["can_view_media"],
                        request=request,
                    )
                except ValidationError as error:
                    form.add_error(None, error)
                else:
                    link = request.build_absolute_uri(
                        reverse("family:redeem", args=[token])
                    )
                    # The token is shown only in this response and never
                    # stored, so this page must not be cached.
                    return render(
                        request,
                        "family/invitation_created.html",
                        {"invitation": invitation, "link": link},
                    )
        return render(request, self.template_name, {"form": form})


class InvitationRevoke(LoginRequiredMixin, StaffOnlyMixin, View):
    def post(self, request, pk):
        invitation = get_object_or_404(Invitation, pk=pk)
        services.revoke(invitation, request.user, request=request)
        messages.success(
            request,
            _("Access for “%(label)s” has been revoked.") % {"label": invitation.label},
        )
        return redirect("family:household")


@method_decorator(never_cache, name="dispatch")
class Redeem(View):
    """Public page behind an invitation link. Reveals nothing until used."""

    template_name = "family/redeem.html"

    def dispatch(self, request, *args, **kwargs):
        if not ratelimit.hit(
            "redeem:{}".format(ratelimit.client_key(request)), 30, 3600
        ):
            return HttpResponse(_("Too many attempts. Try again later."), status=429)
        response = super().dispatch(request, *args, **kwargs)
        response["Referrer-Policy"] = "no-referrer"
        response["X-Robots-Tag"] = "noindex"
        return response

    def get(self, request, token):
        invitation = Invitation.find(token)
        if invitation is None or not invitation.is_usable:
            return render(request, self.template_name, {"invalid": True}, status=404)
        return render(request, self.template_name, {"form": RedeemForm()})

    def post(self, request, token):
        invitation = Invitation.find(token)
        if invitation is None or not invitation.is_usable:
            return render(request, self.template_name, {"invalid": True}, status=404)
        form = RedeemForm(request.POST)
        if not form.is_valid():
            return render(request, self.template_name, {"form": form})
        try:
            user = services.redeem(
                token,
                form.cleaned_data["username"],
                form.cleaned_data["password1"],
                request=request,
            )
        except ValidationError as error:
            form.add_error(None, error)
            return render(request, self.template_name, {"form": form})
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        return redirect("babybuddy:root-router")


class AuditLog(LoginRequiredMixin, StaffOnlyMixin, ListView):
    model = AuditRecord
    template_name = "family/audit_log.html"
    paginate_by = 50


class SettingsHome(LoginRequiredMixin, View):
    """Everything a user can configure, in one place."""

    template_name = "family/settings.html"

    def get(self, request):
        from family.forms import PreferencesForm
        from family.models import Preferences

        form = PreferencesForm(instance=Preferences.for_user(request.user))
        return render(request, self.template_name, {"form": form})

    def post(self, request):
        from family.forms import PreferencesForm
        from family.models import Preferences

        form = PreferencesForm(
            request.POST, instance=Preferences.for_user(request.user)
        )
        if form.is_valid():
            form.save()
            messages.success(request, _("Preferences saved."))
            return redirect("family:settings")
        return render(request, self.template_name, {"form": form})
