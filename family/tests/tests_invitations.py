# -*- coding: utf-8 -*-
import datetime

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from core import models
from family import services
from family.models import AuditRecord, Invitation, hash_token


class InvitationServiceTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_superuser("owner", password="pw")
        cls.alex = models.Child.objects.create(
            first_name="Alex", birth_date="2025-01-01"
        )
        cls.bo = models.Child.objects.create(first_name="Bo", birth_date="2024-01-01")

    def invite(self, **kwargs):
        options = {
            "created_by": self.owner,
            "label": "Weekend sitter",
            "role": "temporary",
            "children": [self.alex],
            "access_until": timezone.now() + datetime.timedelta(days=2),
        }
        options.update(kwargs)
        return services.create_invitation(**options)

    def test_token_is_not_stored_in_plaintext(self):
        invitation, token = self.invite()
        self.assertGreaterEqual(len(token), 40)
        self.assertEqual(invitation.token_hash, hash_token(token))
        self.assertFalse(Invitation.objects.filter(token_hash=token).exists())
        self.assertTrue(
            AuditRecord.objects.filter(action="invitation.created").exists()
        )

    def test_redeem_creates_scoped_expiring_account_once(self):
        invitation, token = self.invite()
        user = services.redeem(token, "grandma", "a-long-password-123")
        self.assertFalse(user.membership.all_children)
        self.assertEqual(list(user.membership.children.all()), [self.alex])
        self.assertEqual(user.settings.access_expires, invitation.access_until)
        self.assertTrue(user.has_perm("core.add_diaperchange"))
        self.assertFalse(user.has_perm("core.view_medication"))
        self.assertFalse(user.has_perm("core.view_temperature"))
        with self.assertRaises(ValidationError):
            services.redeem(token, "someone-else", "a-long-password-123")
        self.assertEqual(
            get_user_model().objects.filter(username="someone-else").count(), 0
        )

    def test_health_permission_is_opt_in(self):
        _, token = self.invite(can_view_health=True)
        user = services.redeem(token, "nurse", "a-long-password-123")
        self.assertTrue(user.has_perm("core.view_medication"))

    def test_expired_link_refused(self):
        invitation, token = self.invite()
        invitation.expires_at = timezone.now() - datetime.timedelta(seconds=1)
        invitation.save()
        with self.assertRaises(ValidationError):
            services.redeem(token, "late", "a-long-password-123")

    def test_unknown_token_refused(self):
        with self.assertRaises(ValidationError):
            services.redeem("nope", "x", "a-long-password-123")
        with self.assertRaises(ValidationError):
            services.redeem("x" * 500, "x", "a-long-password-123")

    def test_validation(self):
        with self.assertRaises(ValidationError):
            self.invite(children=[])
        with self.assertRaises(ValidationError):
            self.invite(access_until=timezone.now() - datetime.timedelta(minutes=1))
        with self.assertRaises(ValidationError):
            self.invite(access_until=timezone.now() + datetime.timedelta(days=365))

    def test_scoped_user_cannot_invite_to_hidden_child(self):
        _, token = self.invite()
        sitter = services.redeem(token, "sitter", "a-long-password-123")
        with self.assertRaises(ValidationError):
            self.invite(created_by=sitter, children=[self.bo])

    def test_revoke_ends_access_immediately(self):
        invitation, token = self.invite()
        user = services.redeem(token, "sitter", "a-long-password-123")
        api_token = Token.objects.create(user=user)
        self.client.login(username="sitter", password="a-long-password-123")
        self.assertEqual(self.client.get(reverse("core:child-list")).status_code, 200)

        services.revoke(invitation, self.owner)

        invitation.refresh_from_db()
        self.assertEqual(invitation.status, "revoked")
        self.assertFalse(Token.objects.filter(pk=api_token.pk).exists())
        response = self.client.get(reverse("core:child-list"))
        self.assertEqual(response.status_code, 302)
        api = APIClient()
        api.credentials(HTTP_AUTHORIZATION="Token " + api_token.key)
        self.assertIn(api.get("/api/children/").status_code, (401, 403))
        self.assertTrue(
            AuditRecord.objects.filter(action="invitation.revoked").exists()
        )

    def test_access_expires_server_side(self):
        _, token = self.invite()
        user = services.redeem(token, "sitter", "a-long-password-123")
        user.settings.access_expires = timezone.now() - datetime.timedelta(seconds=1)
        user.settings.save()
        self.assertFalse(
            self.client.login(username="sitter", password="a-long-password-123")
            and self.client.get(reverse("core:child-list")).status_code == 200
        )
