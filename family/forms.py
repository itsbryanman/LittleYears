# -*- coding: utf-8 -*-
import datetime

from django import forms
from django.contrib.auth import get_user_model, password_validation
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from core.models import Child
from family.models import ROLE_CAREGIVER, ROLE_TEMPORARY, ROLE_VIEWER, Membership

LINK_LIFETIMES = [
    (2, _("2 hours")),
    (24, _("1 day")),
    (48, _("2 days")),
    (168, _("7 days")),
]


class ChildrenField(forms.ModelMultipleChoiceField):
    widget = forms.CheckboxSelectMultiple

    def label_from_instance(self, obj):
        return obj.name()


class InvitationForm(forms.Form):
    label = forms.CharField(
        max_length=100,
        label=_("Who is this for?"),
        help_text=_("Only you see this. Do not include anything sensitive."),
    )
    role = forms.ChoiceField(
        choices=[
            (ROLE_TEMPORARY, _("Temporary caregiver: logs daily care")),
            (ROLE_CAREGIVER, _("Caregiver: daily care and health records")),
            (ROLE_VIEWER, _("Viewer: can look but not change anything")),
        ],
        initial=ROLE_TEMPORARY,
        label=_("Access"),
    )
    children = ChildrenField(queryset=Child.objects.none(), label=_("Children"))
    access_until = forms.DateTimeField(
        label=_("Access ends"),
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}),
        help_text=_("At most 90 days from now."),
    )
    link_hours = forms.TypedChoiceField(
        choices=LINK_LIFETIMES,
        coerce=int,
        initial=24,
        label=_("Link can be used for"),
    )
    can_view_health = forms.BooleanField(
        required=False,
        label=_("Allow access to medication and temperature records"),
    )
    can_view_media = forms.BooleanField(
        required=False, label=_("Allow access to photos and memories")
    )

    def __init__(self, *args, children=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["children"].queryset = (
            children if children is not None else Child.objects.none()
        )
        if not self.is_bound:
            self.initial["access_until"] = (
                timezone.localtime() + datetime.timedelta(days=1)
            ).strftime("%Y-%m-%dT%H:%M")

    def clean_access_until(self):
        value = self.cleaned_data["access_until"]
        if value <= timezone.now():
            raise forms.ValidationError(_("Choose a time in the future."))
        return value


class RedeemForm(forms.Form):
    username = forms.CharField(
        max_length=150,
        label=_("Choose a username"),
        widget=forms.TextInput(attrs={"autocomplete": "username"}),
    )
    password1 = forms.CharField(
        label=_("Choose a password"),
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )
    password2 = forms.CharField(
        label=_("Repeat the password"),
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    def clean_username(self):
        username = self.cleaned_data["username"]
        User = get_user_model()
        User.username_validator(username)
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError(_("That username is taken."))
        return username

    def clean(self):
        cleaned = super().clean()
        p1, p2 = cleaned.get("password1"), cleaned.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", _("The passwords do not match."))
        if p1:
            try:
                password_validation.validate_password(
                    p1, get_user_model()(username=cleaned.get("username", ""))
                )
            except forms.ValidationError as error:
                self.add_error("password1", error)
        return cleaned


class MembershipForm(forms.ModelForm):
    children = ChildrenField(
        queryset=Child.objects.all(), required=False, label=_("Children")
    )

    class Meta:
        model = Membership
        fields = ["all_children", "children", "can_view_media"]

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("all_children") and not cleaned.get("children"):
            self.add_error(
                "children", _("Choose at least one child, or allow all children.")
            )
        return cleaned


class PreferencesForm(forms.ModelForm):
    quick_log = forms.MultipleChoiceField(
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label=_("Quick log buttons on Today"),
    )

    class Meta:
        from family.models import Preferences

        model = Preferences
        fields = ["theme", "quick_log"]
        widgets = {"theme": forms.RadioSelect}

    def __init__(self, *args, **kwargs):
        from dashboard.today import DEFAULT_QUICK, QUICK_ACTIONS

        super().__init__(*args, **kwargs)
        self.fields["quick_log"].choices = [
            (key, value[0]) for key, value in QUICK_ACTIONS.items()
        ]
        if not self.instance.quick_log:
            self.initial["quick_log"] = DEFAULT_QUICK

    def clean_quick_log(self):
        from dashboard.today import QUICK_ACTIONS

        chosen = self.cleaned_data["quick_log"]
        # Keep the order the actions are defined in.
        return [key for key in QUICK_ACTIONS if key in chosen]
