# -*- coding: utf-8 -*-
"""
Outbound HTTP for integrations, with SSRF protection.

* only http and https;
* the host name is resolved once and the connection is made to that
  address, so DNS cannot be switched between the check and the request;
* link-local, multicast, reserved and unspecified addresses (including cloud
  metadata endpoints) are always refused;
* loopback and private network addresses are refused unless an
  administrator explicitly allowed local network access for that
  integration (self-hosted ntfy, Immich, Home Assistant usually live there);
* redirects are never followed; timeouts and response size are bounded.
"""

import http.client
import ipaddress
import json
import socket
import ssl
import urllib.parse
from dataclasses import dataclass

DEFAULT_TIMEOUT = 10
MAX_BYTES = 5 * 1024 * 1024

ALWAYS_BLOCKED = [
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("fd00:ec2::254/128"),
    ipaddress.ip_network("100.100.100.200/32"),
    ipaddress.ip_network("0.0.0.0/8"),
]


class BlockedDestination(Exception):
    pass


class RequestFailed(Exception):
    def __init__(self, message, status=None, retry_after=None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


@dataclass
class Response:
    status: int
    headers: dict
    body: bytes

    def json(self):
        return json.loads(self.body.decode("utf-8"))


def user_agent():
    from babybuddy import VERSION

    return "LittleYears/{} (+https://github.com/itsbryanman/LittleYears)".format(
        VERSION
    )


def check_address(address, allow_local=False):
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if any(ip in net for net in ALWAYS_BLOCKED):
        raise BlockedDestination("{} is not an allowed destination.".format(ip))
    if ip.is_multicast or ip.is_reserved or ip.is_unspecified or ip.is_link_local:
        raise BlockedDestination("{} is not an allowed destination.".format(ip))
    if (ip.is_loopback or ip.is_private) and not allow_local:
        raise BlockedDestination(
            "{} is on a local network. Allow local network access for this "
            "integration to use it.".format(ip)
        )
    return ip


def resolve(host, port, allow_local=False):
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        raise RequestFailed("Could not resolve {}: {}".format(host, error))
    if not infos:
        raise RequestFailed("Could not resolve {}".format(host))
    # Every address the name resolves to must be acceptable.
    for info in infos:
        check_address(info[4][0], allow_local)
    return infos[0][4][0]


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, port, address, timeout):
        super().__init__(host, port, timeout=timeout)
        self._address = address

    def connect(self):
        self.sock = socket.create_connection((self._address, self.port), self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, port, address, timeout, context):
        super().__init__(host, port, timeout=timeout, context=context)
        self._address = address

    def connect(self):
        sock = socket.create_connection((self._address, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def request(
    url,
    method="GET",
    headers=None,
    body=None,
    timeout=DEFAULT_TIMEOUT,
    allow_local=False,
    max_bytes=MAX_BYTES,
):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise BlockedDestination("Only http and https URLs are allowed.")
    if parts.username or parts.password:
        raise BlockedDestination("Credentials in URLs are not allowed.")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    address = resolve(parts.hostname, port, allow_local)
    if parts.scheme == "https":
        connection = _PinnedHTTPSConnection(
            parts.hostname, port, address, timeout, ssl.create_default_context()
        )
    else:
        connection = _PinnedHTTPConnection(parts.hostname, port, address, timeout)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    all_headers = {"User-Agent": user_agent(), "Accept": "application/json"}
    all_headers.update(headers or {})
    if isinstance(body, (dict, list)):
        body = json.dumps(body).encode("utf-8")
        all_headers.setdefault("Content-Type", "application/json")
    elif isinstance(body, str):
        body = body.encode("utf-8")
    try:
        connection.request(method, path, body=body, headers=all_headers)
        response = connection.getresponse()
        data = response.read(max_bytes + 1)
    except (OSError, http.client.HTTPException) as error:
        raise RequestFailed("Connection failed: {}".format(error))
    finally:
        connection.close()
    if len(data) > max_bytes:
        raise RequestFailed("Response too large.")
    result = Response(
        response.status, {k.lower(): v for k, v in response.getheaders()}, data
    )
    if 300 <= response.status < 400:
        raise RequestFailed(
            "Redirects are not followed (HTTP {}).".format(response.status),
            response.status,
        )
    if response.status == 429:
        retry = result.headers.get("retry-after")
        raise RequestFailed(
            "Rate limited by the provider (HTTP 429).",
            429,
            int(retry) if retry and retry.isdigit() else None,
        )
    if response.status >= 400:
        raise RequestFailed("HTTP {}".format(response.status), response.status)
    return result
