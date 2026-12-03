# -*- coding: utf-8 -*-
from django import forms
from django.utils.translation import gettext_lazy as _


class ConfigForm(forms.Form):
    enabled = forms.BooleanField(required=False, label=_("Enabled"))
    allow_local_network = forms.BooleanField(
        required=False,
        label=_("Allow local network addresses"),
        help_text=_(
            "Needed for servers on your home network. Cloud metadata and link-local addresses stay blocked."
        ),
    )
    secret = forms.CharField(
        required=False,
        widget=forms.PasswordInput(
            render_value=False, attrs={"autocomplete": "new-password"}
        ),
        help_text=_("Stored encrypted. Leave empty to keep the current value."),
    )
    clear_secret = forms.BooleanField(
        required=False, label=_("Remove the stored secret")
    )

    def __init__(self, *args, provider, config, **kwargs):
        super().__init__(*args, **kwargs)
        self.provider = provider
        for name, field in provider.settings_fields().items():
            self.fields["s_" + name] = field
            if name in config.settings:
                self.initial["s_" + name] = config.settings[name]
        if provider.secret_label:
            self.fields["secret"].label = provider.secret_label
        else:
            del self.fields["secret"]
            del self.fields["clear_secret"]
        self.initial.setdefault("enabled", config.enabled)
        self.initial.setdefault("allow_local_network", config.allow_local_network)

    def settings_data(self):
        out = {}
        for name, value in self.cleaned_data.items():
            if name.startswith("s_"):
                out[name[2:]] = value
        return out
