# -*- coding: utf-8 -*-
"""
Private file storage and upload checks.

Files stored here are never placed under MEDIA_ROOT and have no public URL;
they are streamed by views that check the requester's access first. Names are
generated (a UUID plus a known extension), so user-supplied file names never
reach the file system.
"""

import io
import os
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.utils.functional import LazyObject
from django.utils.translation import gettext as _

MAX_UPLOAD_BYTES = 15 * 1024 * 1024

IMAGE_FORMATS = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "GIF": ".gif"}
EXTENSION_TYPES = {
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".pdf": "application/pdf",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
    ".webm": "audio/webm",
    ".mp4": "video/mp4",
}


class PrivateStorage(LazyObject):
    def _setup(self):
        self._wrapped = FileSystemStorage(
            location=settings.PRIVATE_MEDIA_ROOT, base_url=None
        )


private_storage = PrivateStorage()


def _sniff(head):
    """Identify a few non-image formats by their leading bytes."""
    if head.startswith(b"%PDF-"):
        return ".pdf"
    if head.startswith(b"ID3") or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return ".mp3"
    if head.startswith(b"OggS"):
        return ".ogg"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return ".webm"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        return ".m4a" if brand in (b"M4A ", b"M4B ") else ".mp4"
    return None


def inspect_upload(upload, allow=("image", "pdf"), max_bytes=MAX_UPLOAD_BYTES):
    """
    Check an uploaded file by its content, not its name or declared type.
    :param allow: any of "image", "pdf", "audio", "video"
    :return: (extension, content_type)
    :raises ValidationError: for oversize, unreadable or disallowed files
    """
    if upload.size is not None and upload.size > max_bytes:
        raise ValidationError(
            _("The file is larger than %(mb)d MB.") % {"mb": max_bytes // (1024 * 1024)}
        )
    upload.seek(0)
    head = upload.read(16)
    upload.seek(0)
    if "image" in allow:
        from PIL import Image, UnidentifiedImageError

        try:
            with Image.open(upload) as image:
                image_format = image.format
                image.verify()
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError):
            image_format = None
        finally:
            upload.seek(0)
        if image_format in IMAGE_FORMATS:
            ext = IMAGE_FORMATS[image_format]
            return ext, EXTENSION_TYPES[ext]
    ext = _sniff(head)
    kinds = {".pdf": "pdf", ".mp3": "audio", ".ogg": "audio", ".m4a": "audio"}
    kinds.update({".webm": "audio", ".mp4": "video"})
    if ext and kinds.get(ext) in allow:
        return ext, EXTENSION_TYPES[ext]
    raise ValidationError(_("This type of file is not supported."))


def save_private(upload, folder, allow=("image", "pdf")):
    """
    Validate and store an upload privately.
    :return: (stored name, content type, size)
    """
    ext, content_type = inspect_upload(upload, allow=allow)
    name = "{}/{}{}".format(folder.strip("/"), uuid.uuid4().hex, ext)
    upload.seek(0)
    stored = private_storage.save(name, upload)
    return stored, content_type, private_storage.size(stored)


def strip_image_metadata(data):
    """
    Re-encode an image without EXIF (including GPS location) and other
    metadata. Orientation is applied first so the picture still looks right.
    :return: (bytes, extension) or None when ``data`` is not an image
    """
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        with Image.open(io.BytesIO(data)) as image:
            image_format = image.format
            image = ImageOps.exif_transpose(image)
            if image_format not in ("JPEG", "PNG", "WEBP"):
                image_format = "PNG"
            if image_format == "JPEG" and image.mode not in ("RGB", "L"):
                image = image.convert("RGB")
            out = io.BytesIO()
            image.save(out, format=image_format)
    except (UnidentifiedImageError, OSError):
        return None
    return out.getvalue(), IMAGE_FORMATS[image_format]


def delete_private(name):
    if name and private_storage.exists(name):
        private_storage.delete(name)


def private_path(name):
    """Absolute path of a stored private file, refusing anything outside."""
    from django.utils._os import safe_join

    return safe_join(settings.PRIVATE_MEDIA_ROOT, name)


def open_private(name):
    path = private_path(name)
    if not os.path.isfile(path):
        raise FileNotFoundError(name)
    return open(path, "rb")


__all__ = [
    "ContentFile",
    "inspect_upload",
    "save_private",
    "strip_image_metadata",
    "private_storage",
]
