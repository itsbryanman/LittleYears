# -*- coding: utf-8 -*-
from django.apps import AppConfig
from django.db.models.signals import post_migrate, post_save
from django.utils.translation import gettext_lazy as _


def ensure_membership(sender, instance, created, raw=False, **kwargs):
    if raw:
        return
    from family.models import Membership
    from family.roles import derive_role

    if not Membership.objects.filter(user=instance).exists():
        Membership.objects.create(user=instance, role=derive_role(instance))


class FamilyConfig(AppConfig):
    name = "family"
    verbose_name = _("Household")

    def ready(self):
        from django.contrib.auth import get_user_model

        from babybuddy import navigation
        from family.roles import sync_groups

        navigation.register(
            "settings",
            _("Settings"),
            "user",
            "family:settings",
            90,
            prefixes=("/household/",),
        )

        # No sender filter: permissions of apps listed later only exist once
        # their own post_migrate has run (see core.apps for the same pattern).
        post_migrate.connect(sync_groups, dispatch_uid="family.sync_groups")
        post_save.connect(
            ensure_membership,
            sender=get_user_model(),
            dispatch_uid="family.ensure_membership",
        )
