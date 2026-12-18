# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Shared pytest fixtures for all tests."""

import hashlib
import io
import json
import re
import tarfile
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest
import yaml

from workloads_manager import config
from workloads_manager.core import registry

COPYRIGHT_HEADER = "# Copyright © Advanced Micro Devices, Inc., or its affiliates.\n#\n# SPDX-License-Identifier: MIT\n"

REGISTRY_HOST = "registry.example.com"
TOKEN_REALM = "https://auth.example.com/token"
TEST_TOKEN = "test-token"
_ROUTE = re.compile(r"/v2/(?P<repository>.+?)/(?P<kind>tags/list|manifests|blobs)(?:/(?P<reference>.+))?")


def build_chart_archive(chart_name: str, version: str, files: dict[str, str], revision: str = "abc1234") -> bytes:
    """Package a chart the way ``helm package`` does: everything under one ``<chart_name>/`` directory."""
    chart_yaml = yaml.safe_dump(
        {
            "apiVersion": "v2",
            "name": chart_name,
            "version": version,
            "annotations": {"org.opencontainers.image.revision": revision},
        }
    )
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for relative_path, content in {"Chart.yaml": chart_yaml, **files}.items():
            data = content.encode()
            info = tarfile.TarInfo(f"{chart_name}/{relative_path}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


@dataclass
class FakeRegistry:
    """An OCI registry serving chart archives, behind a bearer-token challenge."""

    package_dir: Path
    workloads_dir: Path
    archives: dict[str, dict[str, bytes]] = field(default_factory=dict)
    blobs: dict[str, bytes] = field(default_factory=dict)
    token_requests: list[httpx.Request] = field(default_factory=list)

    def publish(
        self,
        workload: str,
        version: str,
        files: dict[str, str] | None = None,
        archive: bytes | None = None,
        revision: str = "abc1234",
    ) -> None:
        """Publish ``workload`` at ``version``, as a well-formed chart unless ``archive`` is given."""
        if archive is None:
            archive = build_chart_archive(workload, version, files or {"values.yaml": "key: value\n"}, revision)
        self.archives.setdefault(f"silogenai/{workload}", {})[version.replace("+", "_")] = archive
        self.blobs[f"sha256:{hashlib.sha256(archive).hexdigest()}"] = archive

    def write_pins(self, content: str) -> Path:
        pin_file = self.package_dir / "CHART_VERSIONS.yaml"
        # Pinned so the suite exercises the same encoding regardless of the runner's locale.
        pin_file.write_text(content, encoding="utf-8")
        return pin_file

    def handle(self, request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith(TOKEN_REALM):
            self.token_requests.append(request)
            return httpx.Response(200, json={"token": TEST_TOKEN})

        if request.headers.get("Authorization") != f"Bearer {TEST_TOKEN}":
            return httpx.Response(
                401, headers={"WWW-Authenticate": f'Bearer realm="{TOKEN_REALM}",service="{REGISTRY_HOST}"'}
            )

        route = _ROUTE.fullmatch(request.url.path)
        if route is None:
            return httpx.Response(404)
        repository, kind, reference = route.group("repository", "kind", "reference")

        if kind == "tags/list" and repository in self.archives:
            return httpx.Response(200, json={"name": repository, "tags": list(self.archives[repository])})
        if kind == "manifests" and (archive := self.archives.get(repository, {}).get(reference)) is not None:
            digest = f"sha256:{hashlib.sha256(archive).hexdigest()}"
            manifest = {"layers": [{"mediaType": registry.HELM_CHART_LAYER_MEDIA_TYPE, "digest": digest}]}
            return httpx.Response(200, content=json.dumps(manifest))
        if kind == "blobs" and reference in self.blobs:
            return httpx.Response(200, content=self.blobs[reference])
        return httpx.Response(404)


@pytest.fixture
def workloads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeRegistry:
    """Point the workloads manager at a fake registry with one pinned workload.

    ``demo`` is pinned to 1.0.0 while 1.1.0 is also published, so a fallback to the
    newest version is always observable.
    """
    package_dir = tmp_path / "package"
    package_dir.mkdir()
    fake = FakeRegistry(package_dir=package_dir, workloads_dir=tmp_path / "ai-workloads")
    fake.publish("demo", "1.0.0")
    fake.publish("demo", "1.1.0", {"values.yaml": "key: newer\n"})
    fake.write_pins(f"{COPYRIGHT_HEADER}\ndemo: 1.0.0\n")

    monkeypatch.setattr(config, "PACKAGE_DIR", package_dir)
    monkeypatch.setattr(config, "WORKLOADS_DIR", str(fake.workloads_dir))
    monkeypatch.setattr(config, "PATCHES_DIR", str(tmp_path / "patches"))
    monkeypatch.setattr(config, "REGISTRY_NAMESPACE", "silogenai")
    monkeypatch.setattr(
        registry, "connect", lambda: registry.RegistryClient(REGISTRY_HOST, transport=httpx.MockTransport(fake.handle))
    )
    return fake


@pytest.fixture
def temp_yaml_file(tmp_path: Path) -> Iterator[Callable[[dict[str, object]], Path]]:
    """Create a temporary YAML file."""

    def _create_temp_yaml(content_dict: dict[str, object]) -> Path:
        with tempfile.NamedTemporaryFile(dir=tmp_path, mode="w", suffix=".yaml", delete=False) as f:
            yaml.dump(content_dict, f)
            temp_file = Path(f.name)
            return temp_file

    yield _create_temp_yaml
