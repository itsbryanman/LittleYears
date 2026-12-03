# -*- coding: utf-8 -*-
import datetime

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from core import models
from family import scope
from family.models import ROLE_CAREGIVER, ROLE_OWNER, ROLE_VIEWER, Membership


class ScopeFixtureMixin:
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.admin = User.objects.create_superuser("owner", password="pw")
        cls.alex = models.Child.objects.create(
            first_name="Alex", birth_date="2025-01-01"
        )
        cls.bo = models.Child.objects.create(first_name="Bo", birth_date="2024-01-01")
        cls.sitter = User.objects.create_user("sitter", password="pw")
        cls.sitter.groups.add(
            Group.objects.get(name="caregiver"),
        )
        membership = cls.sitter.membership
        membership.all_children = False
        membership.save()
        membership.children.set([cls.alex])
        now = timezone.now()
        cls.alex_change = models.DiaperChange.objects.create(
            child=cls.alex,
            time=now - datetime.timedelta(minutes=5),
            wet=True,
            solid=False,
        )
        cls.bo_change = models.DiaperChange.objects.create(
            child=cls.bo,
            time=now - datetime.timedelta(minutes=6),
            wet=True,
            solid=False,
        )


class MembershipDefaultsTestCase(ScopeFixtureMixin, TestCase):
    def test_new_users_get_unscoped_membership(self):
        user = get_user_model().objects.create_user("new", password="pw")
        self.assertTrue(user.membership.all_children)
        self.assertEqual(user.membership.role, ROLE_CAREGIVER)
        self.assertIsNone(scope.child_ids(user))

    def test_roles_derived(self):
        self.assertEqual(self.admin.membership.role, ROLE_OWNER)
        viewer = get_user_model().objects.create_user("viewer", password="pw")
        viewer.groups.add(Group.objects.get(name="read_only"))
        viewer.membership.delete()
        viewer.save()
        self.assertEqual(Membership.objects.get(user=viewer).role, ROLE_VIEWER)

    def test_scoped_helpers(self):
        self.assertEqual(list(scope.visible_children(self.sitter)), [self.alex])
        self.assertTrue(scope.can_access_child(self.sitter, self.alex))
        self.assertFalse(scope.can_access_child(self.sitter, self.bo))
        self.assertFalse(scope.can_access_child(self.sitter, "not-a-number"))
        self.assertEqual(set(scope.visible_children(self.admin)), {self.alex, self.bo})


class WebScopeTestCase(ScopeFixtureMixin, TestCase):
    def setUp(self):
        self.client.force_login(self.sitter)

    def test_list_hides_other_child(self):
        response = self.client.get(reverse("core:diaperchange-list"))
        self.assertEqual(response.status_code, 200)
        self.assertIn(self.alex_change, response.context["object_list"])
        self.assertNotIn(self.bo_change, response.context["object_list"])

    def test_update_of_other_child_is_404(self):
        url = reverse("core:diaperchange-update", args=[self.bo_change.pk])
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(url, {"child": self.bo.pk}).status_code, 404)

    def test_child_detail_and_dashboard_and_reports(self):
        self.assertEqual(
            self.client.get(reverse("core:child", args=[self.bo.slug])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(
                reverse("dashboard:dashboard-child", args=[self.bo.slug])
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(
                reverse("reports:report-list", args=[self.bo.slug])
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("core:child", args=[self.alex.slug])).status_code,
            200,
        )

    def test_form_cannot_target_other_child(self):
        response = self.client.post(
            reverse("core:diaperchange-add"),
            {
                "child": self.bo.pk,
                "time": timezone.localtime().strftime("%Y-%m-%d %H:%M:%S"),
                "wet": "on",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("child", response.context["form"].errors)
        self.assertEqual(models.DiaperChange.objects.filter(child=self.bo).count(), 1)

    def test_dashboard_redirects_to_only_visible_child(self):
        response = self.client.get(reverse("dashboard:dashboard"))
        self.assertRedirects(
            response,
            reverse("dashboard:dashboard-child", args=[self.alex.slug]),
            fetch_redirect_response=False,
        )

    def test_timeline_only_visible_children(self):
        from core.timeline import get_objects

        today = timezone.localtime(self.alex_change.time).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        links = {e["edit_link"] for e in get_objects(today, user=self.sitter)}
        self.assertIn(
            reverse("core:diaperchange-update", args=[self.alex_change.pk]), links
        )
        self.assertNotIn(
            reverse("core:diaperchange-update", args=[self.bo_change.pk]), links
        )
        hidden = get_objects(today, child=self.bo, user=self.sitter)
        self.assertEqual(hidden, [])

    def test_quick_timer_for_hidden_child_is_refused(self):
        response = self.client.post(
            reverse("core:timer-add-quick"), {"child": self.bo.pk}
        )
        self.assertEqual(response.status_code, 404)
        self.assertFalse(models.Timer.objects.filter(child=self.bo).exists())


class ApiScopeTestCase(ScopeFixtureMixin, TestCase):
    def setUp(self):
        self.api = APIClient()
        token = Token.objects.create(user=self.sitter)
        self.api.credentials(HTTP_AUTHORIZATION="Token " + token.key)

    def test_children_list(self):
        response = self.api.get("/api/children/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [c["first_name"] for c in response.json()["results"]], ["Alex"]
        )

    def test_child_detail_by_slug(self):
        self.assertEqual(
            self.api.get(f"/api/children/{self.bo.slug}/").status_code, 404
        )

    def test_changes_list_and_detail(self):
        ids = [r["id"] for r in self.api.get("/api/changes/").json()["results"]]
        self.assertEqual(ids, [self.alex_change.pk])
        self.assertEqual(
            self.api.get(f"/api/changes/{self.bo_change.pk}/").status_code, 404
        )
        self.assertEqual(
            self.api.patch(
                f"/api/changes/{self.bo_change.pk}/", {"wet": False}, format="json"
            ).status_code,
            404,
        )

    def test_create_for_other_child_rejected(self):
        response = self.api.post(
            "/api/changes/",
            {
                "child": self.bo.pk,
                "time": timezone.now().isoformat(),
                "wet": True,
                "solid": False,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("child", response.json())

    def test_move_record_to_other_child_rejected(self):
        response = self.api.patch(
            f"/api/changes/{self.alex_change.pk}/", {"child": self.bo.pk}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.alex_change.refresh_from_db()
        self.assertEqual(self.alex_change.child, self.alex)

    def test_unscoped_admin_sees_everything(self):
        api = APIClient()
        api.force_authenticate(self.admin)
        self.assertEqual(api.get("/api/changes/").json()["count"], 2)


class TagCountScopeTestCase(ScopeFixtureMixin, TestCase):
    def test_tag_counts_only_cover_visible_children(self):
        from django.contrib.auth.models import Permission

        self.sitter.user_permissions.add(Permission.objects.get(codename="view_tag"))
        self.alex_change.tags.add("shared")
        self.bo_change.tags.add("shared")
        tag = models.Tag.objects.get(name="shared")
        self.client.force_login(self.sitter)
        response = self.client.get(reverse("core:tag-list"))
        listed = {
            t.name: t.core_tagged_items__count for t in response.context["object_list"]
        }
        self.assertEqual(listed["shared"], 1)
        response = self.client.get(reverse("core:tag-detail", args=[tag.slug]))
        self.assertEqual(response.context["object"].diaperchange__count, 1)

        self.client.force_login(self.admin)
        response = self.client.get(reverse("core:tag-list"))
        listed = {
            t.name: t.core_tagged_items__count for t in response.context["object_list"]
        }
        self.assertEqual(listed["shared"], 2)


class MediaFlagTestCase(ScopeFixtureMixin, TestCase):
    def setUp(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image
        import io

        buffer = io.BytesIO()
        Image.new("RGB", (4, 4), "white").save(buffer, "PNG")
        self.alex.picture = SimpleUploadedFile("lysecretphoto.png", buffer.getvalue())
        self.alex.save()
        self.addCleanup(self.alex.picture.delete, save=False)
        membership = self.sitter.membership
        membership.can_view_media = False
        membership.save()

    def test_api_hides_picture(self):
        api = APIClient()
        api.force_authenticate(self.sitter)
        data = api.get(f"/api/children/{self.alex.slug}/").json()
        self.assertIsNone(data["picture"])
        api.force_authenticate(self.admin)
        data = api.get(f"/api/children/{self.alex.slug}/").json()
        self.assertTrue(data["picture"])

    def test_pages_hide_picture(self):
        self.client.force_login(self.sitter)
        name = "lysecretphoto"
        for url in (
            reverse("core:child", args=[self.alex.slug]),
            reverse("core:child-list"),
            reverse("core:diaperchange-add"),
        ):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, name)
        self.client.force_login(self.admin)
        response = self.client.get(reverse("core:child-list"))
        self.assertContains(response, name)


class TimerScopeTestCase(ScopeFixtureMixin, TestCase):
    def test_cannot_read_or_consume_hidden_childs_timer(self):
        from django.contrib.auth.models import Permission

        self.sitter.user_permissions.add(
            Permission.objects.get(codename="delete_timer")
        )
        timer = models.Timer.objects.create(
            child=self.bo,
            user=self.admin,
            start=timezone.now() - datetime.timedelta(minutes=30),
        )
        self.client.force_login(self.sitter)
        url = reverse("core:sleep-add") + "?timer={}".format(timer.pk)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("timer", response.context["form"].fields)
        start = timezone.localtime(timer.start).strftime("%Y-%m-%d %H:%M:%S")
        end = timezone.localtime().strftime("%Y-%m-%d %H:%M:%S")
        response = self.client.post(
            url, {"child": self.alex.pk, "start": start, "end": end}
        )
        self.assertTrue(models.Timer.objects.filter(pk=timer.pk).exists())
        self.assertFalse(models.Sleep.objects.exists())


class RoleBackendTestCase(TestCase):
    def test_upstream_groups_unchanged_but_members_get_feature_perms(self):
        caregiver_group = Group.objects.get(name="caregiver")
        self.assertFalse(
            caregiver_group.permissions.filter(
                content_type__app_label="trackers"
            ).exists()
        )
        user = get_user_model().objects.create_user("c", password="pw")
        user.groups.add(caregiver_group)
        user = get_user_model().objects.get(pk=user.pk)
        self.assertTrue(user.has_perm("trackers.add_trackerentry"))
        self.assertFalse(user.has_perm("trackers.add_trackerdefinition"))
        user.is_active = False
        self.assertFalse(user.has_perm("trackers.add_trackerentry"))

    def test_plain_user_gets_nothing(self):
        user = get_user_model().objects.create_user("p", password="pw")
        self.assertFalse(user.has_perm("trackers.view_trackerentry"))
