# -*- coding: utf-8 -*-
import datetime
import re

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core import models
from family.models import AuditRecord, Invitation


class HouseholdViewsTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.owner = User.objects.create_superuser("owner", password="pw")
        cls.plain = User.objects.create_user("plain", password="pw")
        cls.alex = models.Child.objects.create(
            first_name="Alex", last_name="Example", birth_date="2025-01-01"
        )
        cls.bo = models.Child.objects.create(first_name="Bo", birth_date="2024-01-01")

    def setUp(self):
        cache.clear()

    def create_invitation(self):
        self.client.force_login(self.owner)
        access_until = (timezone.localtime() + datetime.timedelta(days=1)).strftime(
            "%Y-%m-%dT%H:%M"
        )
        response = self.client.post(
            reverse("family:invitation-add"),
            {
                "label": "Weekend",
                "role": "temporary",
                "children": [self.alex.pk],
                "access_until": access_until,
                "link_hours": 24,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-cache", response["Cache-Control"])
        link = response.context["link"]
        self.client.logout()
        return link

    def test_non_staff_forbidden(self):
        self.client.force_login(self.plain)
        for name in ("family:household", "family:invitation-add", "family:audit-log"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403)

    def test_invitation_link_reveals_no_child_details(self):
        link = self.create_invitation()
        self.assertNotIn("Alex", link)
        self.assertNotIn("Example", link)
        self.assertNotIn(str(self.alex.pk) + "/", link.split("/invite/")[1])
        path = link.split("testserver")[1]
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Alex")
        self.assertEqual(response["Referrer-Policy"], "no-referrer")

    def test_redeem_flow_logs_in_and_link_is_single_use(self):
        path = self.create_invitation().split("testserver")[1]
        response = self.client.post(
            path,
            {
                "username": "grandma",
                "password1": "correct-horse-battery",
                "password2": "correct-horse-battery",
            },
        )
        self.assertEqual(response.status_code, 302)
        response = self.client.get(reverse("core:child-list"))
        self.assertEqual(list(response.context["object_list"]), [self.alex])
        self.client.logout()
        self.assertEqual(self.client.get(path).status_code, 404)

    def test_redeem_validates_password(self):
        path = self.create_invitation().split("testserver")[1]
        response = self.client.post(
            path, {"username": "x", "password1": "short", "password2": "short"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].errors)
        self.assertFalse(get_user_model().objects.filter(username="x").exists())

    def test_redeem_rate_limited(self):
        for _ in range(30):
            self.client.get(reverse("family:redeem", args=["bogus"]))
        response = self.client.get(reverse("family:redeem", args=["bogus"]))
        self.assertEqual(response.status_code, 429)

    def test_revoke_and_household_page(self):
        self.create_invitation()
        invitation = Invitation.objects.get()
        self.client.force_login(self.owner)
        response = self.client.get(reverse("family:household"))
        self.assertContains(response, "Weekend")
        response = self.client.post(
            reverse("family:invitation-revoke", args=[invitation.pk])
        )
        self.assertRedirects(response, reverse("family:household"))
        invitation.refresh_from_db()
        self.assertEqual(invitation.status, "revoked")
        response = self.client.get(reverse("family:audit-log"))
        self.assertContains(response, "invitation.revoked")

    def test_edit_membership_scope(self):
        self.client.force_login(self.owner)
        membership = self.plain.membership
        url = reverse("family:membership-update", args=[membership.pk])
        response = self.client.post(url, {"children": [self.bo.pk]})
        self.assertRedirects(response, reverse("family:household"))
        membership.refresh_from_db()
        self.assertFalse(membership.all_children)
        self.assertEqual(list(membership.children.all()), [self.bo])
        self.assertTrue(
            AuditRecord.objects.filter(action="membership.changed").exists()
        )
        # Neither all nor any children is refused.
        response = self.client.post(url, {})
        self.assertEqual(response.status_code, 200)

    def test_superuser_cannot_be_narrowed(self):
        self.client.force_login(self.owner)
        url = reverse("family:membership-update", args=[self.owner.membership.pk])
        response = self.client.post(url, {"children": [self.bo.pk]})
        self.assertEqual(response.status_code, 200)
        self.owner.membership.refresh_from_db()
        self.assertTrue(self.owner.membership.all_children)
