# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for the Host header values the AI Gateway addressing scenarios send.

The scenarios run only against a cluster with a deployed model, so this is the only place
the header values can be checked on demand. A wrong value there would not fail the
scenario: the request would go out with the plain hostname and pass for the wrong reason.
"""

import pytest
from GatewayAddress import gateway_host_with_port, headers_addressed_to, hostname_beside_the_gateway


@pytest.mark.parametrize(
    ("gateway_url", "expected"),
    [
        ("https://ai.example.com", "ai.example.com:443"),
        ("https://ai.example.com/", "ai.example.com:443"),
        ("https://ai.example.com/v1", "ai.example.com:443"),
        ("https://ai.example.com:8443", "ai.example.com:8443"),
        ("http://ai.example.com", "ai.example.com:80"),
    ],
)
def test_host_with_port_names_the_port_the_url_implies(gateway_url: str, expected: str) -> None:
    assert gateway_host_with_port(gateway_url) == expected


@pytest.mark.parametrize("gateway_url", ["ai.example.com", "", "ftp://ai.example.com"])
def test_host_with_port_refuses_a_url_it_cannot_read(gateway_url: str) -> None:
    with pytest.raises(ValueError):
        gateway_host_with_port(gateway_url)


def test_hostname_beside_the_gateway_stays_in_the_domain_and_differs() -> None:
    hostname = hostname_beside_the_gateway("https://ai.example.com:8443/v1")

    assert hostname != "ai.example.com"
    assert hostname.endswith(".example.com")
    assert ":" not in hostname


def test_headers_addressed_to_a_host_name_it_beside_the_other_headers() -> None:
    headers = {"Authorization": "Bearer key"}

    addressed = headers_addressed_to(headers, "ai.example.com:443")

    assert addressed == {"Authorization": "Bearer key", "Host": "ai.example.com:443"}
    assert headers == {"Authorization": "Bearer key"}


def test_headers_addressed_to_no_host_stay_as_given() -> None:
    assert headers_addressed_to({"Authorization": "Bearer key"}, None) == {"Authorization": "Bearer key"}
