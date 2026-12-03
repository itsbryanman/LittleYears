# -*- coding: utf-8 -*-
"""
Encryption of integration credentials at rest.

Credentials (API keys, passwords, tokens) are encrypted with Fernet
(AES-128-CBC with HMAC-SHA256). The key comes from the ``INTEGRATION_KEY``
environment variable when set, which lets it be managed separately from the
database and from ``SECRET_KEY``; otherwise it is derived from
``SECRET_KEY``. Either way, anyone holding both the database and the key can
read the credentials: this protects a leaked database or backup, not a
compromised server. Changing the key makes stored credentials unreadable;
they then have to be entered again.
"""

import base64
import os

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings


class SecretUnavailable(Exception):
    """The stored secret cannot be decrypted with the current key."""


def _key():
    configured = os.environ.get("INTEGRATION_KEY")
    if configured:
        material = configured.encode()
    else:
        material = (settings.SECRET_KEY or "").encode()
    if not material:
        raise SecretUnavailable("No key material configured.")
    derived = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"littleyears-integrations",
        info=b"integration-secrets-v1",
    ).derive(material)
    return base64.urlsafe_b64encode(derived)


def encrypt(value):
    if not value:
        return ""
    return Fernet(_key()).encrypt(value.encode("utf-8")).decode("ascii")


def decrypt(token):
    if not token:
        return ""
    try:
        return Fernet(_key()).decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError) as error:
        raise SecretUnavailable(str(error) or "invalid token")


def key_source():
    return "INTEGRATION_KEY" if os.environ.get("INTEGRATION_KEY") else "SECRET_KEY"
