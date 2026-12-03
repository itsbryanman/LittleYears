# -*- coding: utf-8 -*-
"""
Publishing to an MQTT broker (e.g. the one used by Home Assistant).

A minimal MQTT 3.1.1 client: connect, publish at QoS 0, disconnect. It does
not subscribe; Home Assistant buttons log entries through the REST API.
"""

import json
import socket
import ssl
import struct

from django import forms
from django.utils.translation import gettext_lazy as _

from integrations import http
from integrations.registry import Provider, register

TIMEOUT = 10


class MQTTError(Exception):
    pass


def _encode_length(length):
    out = bytearray()
    while True:
        byte = length % 128
        length //= 128
        if length:
            byte |= 0x80
        out.append(byte)
        if not length:
            return bytes(out)


def _string(value):
    data = value.encode("utf-8")
    if len(data) > 65535:
        raise MQTTError("String too long for MQTT.")
    return struct.pack("!H", len(data)) + data


def connect_packet(client_id, username=None, password=None, keepalive=30):
    flags = 0x02  # clean session
    payload = _string(client_id)
    if username:
        flags |= 0x80
        payload += _string(username)
        if password:
            flags |= 0x40
            payload += _string(password)
    variable = _string("MQTT") + bytes([4, flags]) + struct.pack("!H", keepalive)
    body = variable + payload
    return bytes([0x10]) + _encode_length(len(body)) + body


def publish_packet(topic, payload, retain=False):
    if isinstance(payload, (dict, list)):
        payload = json.dumps(payload, separators=(",", ":"))
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    body = _string(topic) + payload
    return bytes([0x30 | (0x01 if retain else 0)]) + _encode_length(len(body)) + body


DISCONNECT = bytes([0xE0, 0x00])


def _read_exact(sock, n):
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise MQTTError("Broker closed the connection.")
        data += chunk
    return data


def publish(
    host,
    port,
    messages,
    username=None,
    password=None,
    tls=False,
    allow_local=False,
    client_id="littleyears",
):
    """
    :param messages: iterable of (topic, payload, retain)
    """
    address = http.resolve(host, port, allow_local)
    sock = socket.create_connection((address, port), TIMEOUT)
    try:
        if tls:
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
        sock.settimeout(TIMEOUT)
        sock.sendall(connect_packet(client_id, username, password))
        header = _read_exact(sock, 4)
        if header[0] != 0x20 or header[1] != 0x02:
            raise MQTTError("Unexpected reply from broker.")
        if header[3] != 0:
            codes = {
                1: "unacceptable protocol version",
                2: "client id rejected",
                3: "server unavailable",
                4: "bad user name or password",
                5: "not authorised",
            }
            raise MQTTError(
                "Broker refused the connection: " + codes.get(header[3], str(header[3]))
            )
        count = 0
        for topic, payload, retain in messages:
            sock.sendall(publish_packet(topic, payload, retain))
            count += 1
        sock.sendall(DISCONNECT)
        return count
    except OSError as error:
        raise MQTTError("Connection failed: {}".format(error))
    finally:
        sock.close()


@register
class MQTT(Provider):
    slug = "mqtt"
    name = "MQTT / Home Assistant"
    category = "smart-home"
    description = _(
        "Publishes the last feeding, diaper change and sleep, running timers and "
        "routine events to an MQTT broker, with Home Assistant discovery."
    )
    data_flow = _(
        "Sends times of the latest activities and timer status for each child "
        "to your MQTT broker. Children are identified by number unless you "
        "turn on child names. No notes, health records or photos are sent."
    )
    secret_label = _("Password (optional)")
    local_network_typical = True
    sends_household_data = True

    def settings_fields(self):
        return {
            "host": forms.CharField(label=_("Broker host"), max_length=255),
            "port": forms.IntegerField(
                label=_("Port"), initial=1883, min_value=1, max_value=65535
            ),
            "username": forms.CharField(
                label=_("User name"), required=False, max_length=255
            ),
            "tls": forms.BooleanField(label=_("Use TLS"), required=False),
            "prefix": forms.SlugField(
                label=_("Topic prefix"), initial="littleyears", max_length=50
            ),
            "discovery": forms.BooleanField(
                label=_("Home Assistant discovery"), required=False, initial=True
            ),
            "child_names": forms.BooleanField(
                label=_("Include child first names"),
                required=False,
                help_text=_("Otherwise entities are named “Child 1”, “Child 2”."),
            ),
        }

    def publish(self, config, messages):
        s = config.settings
        return publish(
            s["host"],
            int(s.get("port") or 1883),
            messages,
            username=s.get("username") or None,
            password=config.get_secret() or None,
            tls=bool(s.get("tls")),
            allow_local=config.allow_local_network,
        )

    def test(self, config):
        prefix = config.settings.get("prefix") or "littleyears"
        self.publish(config, [("{}/status".format(prefix), "online", True)])
        return _("Connected and published a status message.")
