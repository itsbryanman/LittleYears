# -*- coding: utf-8 -*-
import io
import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image
from rest_framework.test import APIClient

from core import models
from family.tests.tests_scope import ScopeFixtureMixin

MEDIA = tempfile.mkdtemp()


def png(name):
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), "white").save(buffer, "PNG")
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/png")


@override_settings(MEDIA_ROOT=MEDIA)
class ProtectedMediaTestCase(ScopeFixtureMixin, TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        self.alex.picture = png("alexpic.png")
        self.alex.save()
        self.bo.picture = png("bopic.png")
        self.bo.save()
        self.note = models.Note.objects.create(
            child=self.bo, note="x", image=png("bonote.png")
        )

    def url(self, field):
        return "/media/" + field.name

    def test_anonymous_redirected(self):
        response = self.client.get(self.url(self.alex.picture))
        self.assertEqual(response.status_code, 302)

    def test_owner_can_fetch(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.url(self.alex.picture))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/png")
        self.assertIn("private", response["Cache-Control"])
        b"".join(response.streaming_content)

    def test_scoped_user_cannot_fetch_other_childs_media(self):
        self.client.force_login(self.sitter)
        response = self.client.get(self.url(self.alex.picture))
        self.assertEqual(response.status_code, 200)
        b"".join(response.streaming_content)
        self.assertEqual(self.client.get(self.url(self.bo.picture)).status_code, 404)
        self.assertEqual(self.client.get(self.url(self.note.image)).status_code, 404)

    def test_user_without_photo_access(self):
        membership = self.sitter.membership
        membership.can_view_media = False
        membership.save()
        self.client.force_login(self.sitter)
        self.assertEqual(self.client.get(self.url(self.alex.picture)).status_code, 404)

    def test_traversal_and_unknown_files_refused(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get("/media/../manage.py").status_code, 404)
        self.assertEqual(
            self.client.get("/media/child/picture/unknown.png").status_code, 404
        )

    def test_thumbnail_checked_against_source(self):
        self.client.force_login(self.sitter)
        stem = self.bo.picture.name.rsplit(".", 1)[0]
        response = self.client.get("/media/CACHE/images/{}/thumb.jpg".format(stem))
        self.assertEqual(response.status_code, 404)

    def test_note_image_hidden_in_api_without_photo_access(self):
        membership = self.sitter.membership
        membership.can_view_media = False
        membership.all_children = True
        membership.save()
        api = APIClient()
        api.force_authenticate(self.sitter)
        results = api.get("/api/notes/").json()["results"]
        self.assertTrue(results)
        self.assertTrue(all(r["image"] is None for r in results))
        response = api.post(
            "/api/notes/",
            {"child": self.alex.pk, "note": "x", "image": png("new.png")},
            format="multipart",
        )
        self.assertEqual(response.status_code, 400)

    def test_note_form_has_no_image_field_without_photo_access(self):
        from django.urls import reverse

        membership = self.sitter.membership
        membership.can_view_media = False
        membership.save()
        self.client.force_login(self.sitter)
        response = self.client.get(reverse("core:note-add"))
        self.assertNotIn("image", response.context["form"].fields)
