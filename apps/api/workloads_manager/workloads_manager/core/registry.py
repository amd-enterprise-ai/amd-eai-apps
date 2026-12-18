# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Pull packaged Helm charts from an OCI registry.

Talks the OCI distribution API directly rather than shelling out to ``helm pull``:
``wm update`` also has to list a repository's tags, which Helm cannot do, and one
client keeps a single credential flow for both.
"""

import base64
import hashlib
import re
import ssl
from types import TracebackType
from typing import Self

import httpx
import truststore

from .. import config

HELM_CHART_LAYER_MEDIA_TYPE = "application/vnd.cncf.helm.chart.content.v1.tar+gzip"
_MANIFEST_MEDIA_TYPE = "application/vnd.oci.image.manifest.v1+json"
_CHALLENGE_PARAM = re.compile(r'(\w+)="([^"]*)"')
_CREDENTIALS_HINT = "set WM_REGISTRY_USERNAME and WM_REGISTRY_PASSWORD"


class RegistryError(Exception):
    """A chart could not be listed or pulled from the registry."""


class RegistryClient:
    """Read-only client for the charts a single registry host serves."""

    def __init__(
        self,
        registry: str,
        username: str | None = None,
        password: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._registry = registry
        self._credentials = (username, password) if username and password else None
        # httpx drops the Authorization header when a redirect leaves the registry host,
        # so a registry token is never forwarded to the CDN that serves blobs. The OS trust
        # store is used, as git does, so a TLS-inspecting corporate proxy is trusted too.
        self._client = httpx.Client(
            base_url=f"https://{registry}",
            transport=transport,
            follow_redirects=True,
            timeout=60.0,
            verify=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT),
        )
        self._authorization: dict[str, str] = {}

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        self._client.close()

    def list_tags(self, repository: str) -> list[str]:
        """Return every tag in ``repository``, following the registry's pagination."""
        tags: list[str] = []
        url: str | None = f"/v2/{repository}/tags/list?n=1000"
        while url:
            response = self._get(url, repository)
            tags.extend(response.json().get("tags") or [])
            url = response.links.get("next", {}).get("url")
        return tags

    def pull_chart(self, repository: str, tag: str) -> bytes:
        """Return the packaged chart archive that ``repository:tag`` points at."""
        reference = f"{self._registry}/{repository}:{tag}"
        manifest = self._get(
            f"/v2/{repository}/manifests/{tag}", repository, headers={"Accept": _MANIFEST_MEDIA_TYPE}
        ).json()
        layers = [
            layer for layer in manifest.get("layers", []) if layer.get("mediaType") == HELM_CHART_LAYER_MEDIA_TYPE
        ]
        if len(layers) != 1:
            raise RegistryError(f"{reference} is not a Helm chart (found {len(layers)} chart layers)")

        digest = layers[0]["digest"]
        algorithm, _, expected = digest.partition(":")
        if algorithm != "sha256":
            raise RegistryError(f"{reference} uses unsupported digest algorithm '{algorithm}'")

        content = self._get(f"/v2/{repository}/blobs/{digest}", repository).content
        if hashlib.sha256(content).hexdigest() != expected:
            raise RegistryError(f"{reference} chart archive does not match its digest {digest}")
        return content

    def _get(self, url: str, repository: str, headers: dict[str, str] | None = None) -> httpx.Response:
        request_headers = dict(headers or {})
        if repository in self._authorization:
            request_headers["Authorization"] = self._authorization[repository]

        response = self._client.get(url, headers=request_headers)
        # Answered whether or not a token is cached: registry tokens expire within minutes,
        # so one cached at the start of a long run can be rejected partway through it.
        if response.status_code == httpx.codes.UNAUTHORIZED:
            self._authorization[repository] = self._authorize(response, repository)
            request_headers["Authorization"] = self._authorization[repository]
            response = self._client.get(url, headers=request_headers)

        if response.status_code in (httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN, httpx.codes.NOT_FOUND):
            # Registries such as Docker Hub answer a private repository with 401 or 404
            # rather than 403, so a missing chart and missing credentials look the same.
            hint = "" if self._credentials else f" (no registry credentials configured, {_CREDENTIALS_HINT})"
            raise RegistryError(
                f"{self._registry}/{repository}: {url} returned {response.status_code}, "
                f"the chart does not exist or these credentials cannot read it{hint}"
            )
        if response.is_error:
            raise RegistryError(f"{self._registry}/{repository}: {url} returned {response.status_code}")
        return response

    def _authorize(self, challenge: httpx.Response, repository: str) -> str:
        """Answer the registry's WWW-Authenticate challenge and return the Authorization header value."""
        scheme, _, params = challenge.headers.get("WWW-Authenticate", "").partition(" ")

        if scheme.lower() == "basic":
            if not self._credentials:
                raise RegistryError(f"{self._registry} requires credentials, {_CREDENTIALS_HINT}")
            encoded = base64.b64encode(":".join(self._credentials).encode()).decode()
            return f"Basic {encoded}"

        if scheme.lower() != "bearer":
            raise RegistryError(f"{self._registry} requested unsupported authentication scheme '{scheme}'")

        challenge_params = dict(_CHALLENGE_PARAM.findall(params))
        realm = challenge_params.pop("realm", None)
        if not realm:
            raise RegistryError(f"{self._registry} sent a bearer challenge without a token realm")
        challenge_params.setdefault("scope", f"repository:{repository}:pull")

        # Without credentials the realm hands out an anonymous token, which is enough for public charts.
        token_response = self._client.get(realm, params=challenge_params, auth=self._credentials)
        if token_response.is_error:
            raise RegistryError(
                f"{self._registry}: token request for {repository} returned {token_response.status_code}, "
                f"check the registry credentials ({_CREDENTIALS_HINT})"
            )
        body = token_response.json()
        token = body.get("token") or body.get("access_token")
        if not token:
            raise RegistryError(f"{self._registry}: token response for {repository} carried no token")
        return f"Bearer {token}"


def connect() -> RegistryClient:
    """Return a client for the configured chart registry."""
    return RegistryClient(config.REGISTRY, config.REGISTRY_USERNAME, config.REGISTRY_PASSWORD)
