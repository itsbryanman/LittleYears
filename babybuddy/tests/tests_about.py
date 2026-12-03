# -*- coding: utf-8 -*-
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse


class AboutViewTestCase(TestCase):
    def test_requires_login(self):
        response = self.client.get(reverse("babybuddy:about"))
        self.assertEqual(response.status_code, 302)

    def test_shows_upstream_attribution_and_license(self):
        user = get_user_model().objects.create_user("about", password="pw")
        self.client.force_login(user)
        response = self.client.get(reverse("babybuddy:about"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Baby Buddy 2.11.0")
        self.assertContains(response, "github.com/babybuddy/babybuddy")
        self.assertContains(response, "Baby Buddy&#x27;s Contributors")
        self.assertContains(response, "BSD 2-Clause License")
