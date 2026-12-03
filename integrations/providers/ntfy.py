# -*- coding: utf-8 -*-
import urllib.parse

from django import forms
from django.utils.translation import gettext_lazy as _

from integrations import http
from integrations.registry import Provider, register


@register
class Ntfy(Provider):
    slug = "ntfy"
    name = "ntfy"
    category = "notifications"
    description = _("Private push notifications for reminders, handovers and supplies.")
    data_flow = _(
        "Sends the notification title and text to the ntfy server and topic you "
        "choose. By default the text is generic (“You have a LittleYears "
        "reminder”) so nothing about your family appears on a lock screen; "
        "turn on detailed notifications to include the reminder text."
    )
    secret_label = _("Access token (optional)")
    secret_help = _("For servers or topics that require authentication.")
    local_network_typical = True
    sends_household_data = True

    def settings_fields(self):
        return {
            "server": forms.URLField(
                label=_("Server"),
                initial="https://ntfy.sh",
                help_text=_("Your ntfy server."),
            ),
            "topic": forms.SlugField(
                label=_("Topic"),
                max_length=64,
                help_text=_(
                    "Use a long, unguessable name; anyone who knows it can read it."
                ),
            ),
            "detailed": forms.BooleanField(
                label=_("Detailed notifications"),
                required=False,
                help_text=_("Include the reminder text instead of a generic message."),
            ),
            "site_url": forms.URLField(
                label=_("LittleYears address"),
                required=False,
                help_text=_("Used to make notifications open LittleYears when tapped."),
            ),
        }

    def send(self, config, title, message, path=None, priority=3):
        settings = config.settings
        if not settings.get("detailed"):
            title, message = "LittleYears", str(_("You have a LittleYears reminder."))
        url = "{}/{}".format(
            settings["server"].rstrip("/"), urllib.parse.quote(settings["topic"])
        )
        headers = {
            "Title": title.encode("utf-8").decode("latin-1", "replace"),
            "Priority": str(priority),
        }
        if path and settings.get("site_url"):
            headers["Click"] = settings["site_url"].rstrip("/") + path
        secret = config.get_secret()
        if secret:
            headers["Authorization"] = "Bearer " + secret
        http.request(
            url,
            method="POST",
            headers=headers,
            body=message,
            allow_local=config.allow_local_network,
        )

    def test(self, config):
        self.send(config, "LittleYears", str(_("Test notification from LittleYears.")))
        return _("Test notification sent.")
