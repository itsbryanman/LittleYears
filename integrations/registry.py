# -*- coding: utf-8 -*-
"""
Integration providers.

Each provider declares what it is for, exactly what data leaves the server
(``data_flow``), the settings it needs and how to test it. Providers are
disabled until an administrator enables them, and a failing provider only
records its error: it never blocks logging care.
"""

from django import forms

_providers = {}


class Provider:
    slug = ""
    name = ""
    description = ""
    #: Plain statement of what leaves the server, to whom.
    data_flow = ""
    #: Priority in the product plan, informational.
    category = "other"
    secret_label = ""
    secret_help = ""
    local_network_typical = False
    #: True when the provider only reads public data and sends nothing
    #: about the household.
    sends_household_data = False

    def settings_fields(self):
        """Extra (non-secret) form fields, as {name: forms.Field}."""
        return {}

    def test(self, config):
        """Check connectivity; return a short message or raise."""
        raise NotImplementedError

    def config(self):
        from integrations.models import IntegrationConfig

        config, _created = IntegrationConfig.objects.get_or_create(provider=self.slug)
        return config


def register(provider_class):
    provider = provider_class()
    _providers[provider.slug] = provider
    return provider_class


def get(slug):
    return _providers.get(slug)


def all_providers():
    return sorted(_providers.values(), key=lambda p: (p.category, p.name))


def enabled_config(slug):
    """The provider's config if it is enabled, else None."""
    from integrations.models import IntegrationConfig

    return IntegrationConfig.objects.filter(provider=slug, enabled=True).first()


URLField = forms.URLField
CharField = forms.CharField
