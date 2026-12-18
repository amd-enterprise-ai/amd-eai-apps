# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Host header values for requests that address the AI Gateway in other ways than its plain hostname.

A client whose base URL names the port, such as ``https://ai.example.com:443/v1``, may send
``Host: ai.example.com:443``. The HTTP library these tests use drops a default port from the
header, so the scenarios set the header themselves, and this module computes its value.
"""

from collections.abc import Mapping
from urllib.parse import urlsplit

_DEFAULT_PORTS = {"http": 80, "https": 443}


def _hostname(gateway_url: str) -> str:
    hostname = urlsplit(gateway_url).hostname
    if not hostname:
        raise ValueError(f"AI Gateway URL has no hostname: {gateway_url!r}")
    return hostname


def gateway_host_with_port(gateway_url: str) -> str:
    """Return ``hostname:port`` for the gateway, with the scheme's port when the URL names none."""
    parts = urlsplit(gateway_url)
    port = parts.port or _DEFAULT_PORTS.get(parts.scheme)
    if port is None:
        raise ValueError(f"AI Gateway URL has no port and an unknown scheme: {gateway_url!r}")
    return f"{_hostname(gateway_url)}:{port}"


def hostname_beside_the_gateway(gateway_url: str) -> str:
    """Return a hostname in the gateway's domain that is not the gateway's own."""
    return f"not-{_hostname(gateway_url)}"


def headers_addressed_to(headers: Mapping[str, str], host: str | None) -> dict[str, str]:
    """Return the headers with ``Host`` set to ``host``, or as given when ``host`` is None."""
    addressed = dict(headers)
    if host is not None:
        addressed["Host"] = host
    return addressed
