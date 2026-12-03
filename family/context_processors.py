# -*- coding: utf-8 -*-
from family.models import THEME_AUTO, Preferences
from family.scope import can_view_media


def preferences(request):
    user = getattr(request, "user", None)
    theme = THEME_AUTO
    if user is not None and getattr(user, "is_authenticated", False):
        prefs = Preferences.objects.filter(user=user).only("theme").first()
        if prefs is not None:
            theme = prefs.theme
    return {
        "ly_theme": theme,
        "ly_hide_media": user is not None and not can_view_media(user),
    }
