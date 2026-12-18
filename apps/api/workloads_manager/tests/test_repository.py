# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for fetching the pinned charts, moving the pins, and reporting their status."""

import base64
import hashlib
import itertools
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import git
import httpx
import pytest
import yaml

from tests.conftest import COPYRIGHT_HEADER, REGISTRY_HOST, TOKEN_REALM, FakeRegistry, build_chart_archive
from workloads_manager.core import patches, registry, repository
from workloads_manager.core.repository import ChartVersion

# Reads the pins directly rather than through initialize(), because the rest of that
# function needs a registry that cannot be built inside a one-line -c program.
_READ_PINS_PROBE = (
    "import sys;"
    "from workloads_manager import config;"
    "from workloads_manager.core import repository;"
    "config.PACKAGE_DIR = sys.argv[1];"
    "print(repository.read_pins()['demo'])"
)


def _fetched_values(workloads: FakeRegistry, workload: str = "demo") -> str:
    return (workloads.workloads_dir / "workloads" / workload / "helm" / "values.yaml").read_text()


def _fetched_version(workloads: FakeRegistry, workload: str = "demo") -> str:
    chart_yaml = workloads.workloads_dir / "workloads" / workload / "helm" / "Chart.yaml"
    return yaml.safe_load(chart_yaml.read_text())["version"]


def test_initialize_fetches_the_pinned_version(workloads: FakeRegistry) -> None:
    """The pinned version is fetched, not the newest one."""
    result = repository.initialize()

    assert result["success"] is True
    assert result["charts"] == {"demo": "1.0.0"}
    assert _fetched_version(workloads) == "1.0.0"
    assert _fetched_values(workloads) == "key: value\n"


def test_initialize_unpacks_charts_into_the_layout_patches_target(workloads: FakeRegistry) -> None:
    """Patches and registration address files as workloads/<workload>/helm/<path>."""
    assert repository.initialize()["success"] is True

    helm_dir = workloads.workloads_dir / "workloads" / "demo" / "helm"
    assert sorted(p.name for p in helm_dir.iterdir()) == ["Chart.yaml", "values.yaml"]


def test_initialize_commits_the_pristine_charts_to_the_baseline_branch(workloads: FakeRegistry) -> None:
    """Patches are created by diffing against the baseline branch, so it must hold the unpatched charts."""
    assert repository.initialize()["success"] is True

    with git.Repo(workloads.workloads_dir) as repo:
        assert repo.active_branch.name == "main"
        assert not repo.is_dirty(untracked_files=True)
        assert "demo 1.0.0" in repo.head.commit.message


def test_initialize_fetches_every_pinned_workload(workloads: FakeRegistry) -> None:
    workloads.publish("other", "2.0.0")
    workloads.write_pins(f"{COPYRIGHT_HEADER}\ndemo: 1.0.0\nother: 2.0.0\n")

    result = repository.initialize()

    assert result["success"] is True
    assert result["charts"] == {"demo": "1.0.0", "other": "2.0.0"}
    assert _fetched_version(workloads, "other") == "2.0.0"


def test_initialize_discards_local_edits(workloads: FakeRegistry) -> None:
    """Every init rebuilds the tree, so a patch is always applied to pristine charts."""
    assert repository.initialize()["success"] is True
    (workloads.workloads_dir / "workloads" / "demo" / "helm" / "values.yaml").write_text("key: edited\n")

    assert repository.initialize()["success"] is True

    assert _fetched_values(workloads) == "key: value\n"


def test_initialize_does_not_reuse_a_checkout_it_did_not_create(workloads: FakeRegistry) -> None:
    """A checkout of the old monorepo carries unrelated history and must not become the baseline."""
    with git.Repo.init(workloads.workloads_dir, initial_branch="main") as legacy:
        (workloads.workloads_dir / "README.md").write_text("legacy\n")
        legacy.index.add(["README.md"])
        legacy.index.commit("Legacy monorepo commit")

    assert repository.initialize()["success"] is True

    with git.Repo(workloads.workloads_dir) as repo:
        assert len(list(repo.iter_commits())) == 1
    assert not (workloads.workloads_dir / "README.md").exists()


def test_initialize_fails_when_the_pinned_version_is_not_published(workloads: FakeRegistry) -> None:
    """An unpublished pin fails loudly instead of settling for another version."""
    workloads.write_pins(f"{COPYRIGHT_HEADER}\ndemo: 9.9.9\n")

    result = repository.initialize()

    assert result["success"] is False
    assert "silogenai/demo" in result["message"]
    assert "9.9.9" in result["message"]
    assert "charts" not in result


def test_a_failed_fetch_leaves_the_previous_tree_in_place(workloads: FakeRegistry) -> None:
    """The tree is swapped only once every chart is fetched, so a broken pin cannot wipe it."""
    assert repository.initialize()["success"] is True
    workloads.write_pins(f"{COPYRIGHT_HEADER}\ndemo: 9.9.9\n")

    assert repository.initialize()["success"] is False

    assert _fetched_version(workloads) == "1.0.0"
    leftovers = [p.name for p in workloads.workloads_dir.parent.iterdir() if p.name.startswith(".ai-workloads-")]
    assert leftovers == []


def test_initialize_rejects_an_archive_that_is_not_the_expected_chart(workloads: FakeRegistry) -> None:
    """A mispublished chart is refused rather than unpacked under the wrong workload."""
    workloads.publish("demo", "1.0.0", archive=build_chart_archive("aiworkload-something-else", "1.0.0", {}))

    result = repository.initialize()

    assert result["success"] is False
    assert "aiworkload-something-else" in result["message"]


def test_initialize_rejects_an_archive_that_escapes_its_directory(workloads: FakeRegistry) -> None:
    """Archive members are extracted with tarfile's data filter, which refuses path traversal."""
    archive = build_chart_archive("demo", "1.0.0", {"../../escaped.txt": "outside\n"})
    workloads.publish("demo", "1.0.0", archive=archive)

    result = repository.initialize()

    assert result["success"] is False
    assert not (workloads.workloads_dir.parent / "escaped.txt").exists()


def test_initialize_fails_when_the_pin_file_is_missing(workloads: FakeRegistry) -> None:
    """A missing pin file is an error, not a licence to fetch the newest charts."""
    (workloads.package_dir / "CHART_VERSIONS.yaml").unlink()

    result = repository.initialize()

    assert result["success"] is False
    # FileNotFoundError already quotes the path, so assert the wrapper's own words.
    assert "Could not read pin file" in result["message"]


@pytest.mark.parametrize("content", ["", COPYRIGHT_HEADER, "   \n\n"])
def test_initialize_fails_when_the_pin_file_pins_nothing(workloads: FakeRegistry, content: str) -> None:
    workloads.write_pins(content)

    result = repository.initialize()

    assert result["success"] is False
    assert "pins no charts" in result["message"]


def test_initialize_fails_when_the_pin_file_is_not_a_mapping(workloads: FakeRegistry) -> None:
    workloads.write_pins(f"{COPYRIGHT_HEADER}\n- demo\n")

    result = repository.initialize()

    assert result["success"] is False
    assert "must map workload names to chart versions" in result["message"]


def test_initialize_fails_when_the_pin_file_is_not_yaml(workloads: FakeRegistry) -> None:
    workloads.write_pins(f"{COPYRIGHT_HEADER}\ndemo: [1.0.0\n")

    result = repository.initialize()

    assert result["success"] is False
    assert "is not valid YAML" in result["message"]


def test_initialize_fails_when_the_pin_file_is_not_utf8(workloads: FakeRegistry) -> None:
    """A corrupted pin file is a pin error, not an unhandled decode error."""
    (workloads.package_dir / "CHART_VERSIONS.yaml").write_bytes(b"# header\n\xff\xfe\xfd\n")

    result = repository.initialize()

    assert result["success"] is False
    assert "Could not read pin file" in result["message"]


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX permissions enforced")
def test_initialize_fails_when_the_pin_file_is_unreadable(workloads: FakeRegistry) -> None:
    pin_file = workloads.package_dir / "CHART_VERSIONS.yaml"
    pin_file.chmod(0o000)

    try:
        result = repository.initialize()
    finally:
        pin_file.chmod(0o644)

    assert result["success"] is False
    assert str(pin_file) in result["message"]
    assert "Could not read pin file" in result["message"]


@pytest.mark.parametrize(
    "value",
    [
        "not-a-version",
        # YAML reads this as the float 1.0, which cannot name an exact chart version.
        "1.0",
        # Leading zeros are not semver, and a registry would treat them as a different tag.
        "01.0.0",
        # Opens like a version, so a pattern that matched a prefix would accept it.
        "1.0.0-",
        "1.0.0 latest",
    ],
)
def test_initialize_fails_when_a_pin_is_not_a_semantic_version(workloads: FakeRegistry, value: str) -> None:
    """A pin that is not an exact version is reported with the offending value."""
    workloads.write_pins(f"{COPYRIGHT_HEADER}\ndemo: {value}\n")

    result = repository.initialize()

    assert result["success"] is False
    assert "not a semantic version" in result["message"]
    assert f"'{value}'" in result["message"]


@pytest.mark.parametrize("workload", ["../escape", "Demo", "-demo"])
def test_initialize_fails_when_a_pin_names_an_invalid_workload(workloads: FakeRegistry, workload: str) -> None:
    """Workload names become paths and registry repositories, so they are validated first."""
    workloads.write_pins(f"{COPYRIGHT_HEADER}\n'{workload}': 1.0.0\n")

    result = repository.initialize()

    assert result["success"] is False
    assert "not a workload name" in result["message"]


def test_pins_are_read_as_utf8_regardless_of_the_locale(tmp_path: Path) -> None:
    """A valid pin file must read the same everywhere, not only where the locale is UTF-8."""
    package_dir = tmp_path / "package"
    package_dir.mkdir()
    # The copyright header carries a non-ASCII character, so a read that falls back
    # to an ASCII locale rejects a pin file that is perfectly valid.
    (package_dir / "CHART_VERSIONS.yaml").write_text(f"{COPYRIGHT_HEADER}\ndemo: 1.0.0\n", encoding="utf-8")

    # Only a subprocess can observe this: the interpreter resolves its default text
    # encoding once at startup, so the ambient locale cannot be changed from inside
    # a running test, and in a UTF-8 environment an unpinned read passes either way.
    env = {
        **os.environ,
        "LC_ALL": "C",
        "LANG": "C",
        # Left unset, CPython coerces the C locale to C.UTF-8 and enables UTF-8 mode,
        # which would restore the very default this test exists to remove.
        "PYTHONCOERCECLOCALE": "0",
        "PYTHONUTF8": "0",
    }
    probe = subprocess.run(
        [sys.executable, "-c", _READ_PINS_PROBE, str(package_dir)],
        capture_output=True,
        text=True,
        env=env,
    )

    assert probe.returncode == 0, probe.stderr
    assert probe.stdout.strip() == "1.0.0"


@pytest.mark.parametrize(
    ("candidate", "current", "expected"),
    [
        ("1.1.0", "1.0.0", True),
        ("1.0.1", "1.0.0", True),
        ("1.0.0", "1.0.0", False),
        ("1.0.0", "1.1.0", False),
        # A release outranks the pre-releases leading up to it.
        ("0.1.0", "0.1.0-dev.5", True),
        ("0.0.9", "0.1.0-dev.5", False),
    ],
)
def test_release_precedence(candidate: str, current: str, expected: bool) -> None:
    release, pin = ChartVersion.parse(candidate), ChartVersion.parse(current)
    assert release is not None and pin is not None

    assert release.supersedes(pin) is expected


def test_build_metadata_maps_to_the_tag_helm_publishes() -> None:
    """OCI tags cannot contain "+", so Helm publishes build metadata with "_"."""
    version = ChartVersion.parse("1.0.0+build.7")
    assert version is not None

    assert version.tag == "1.0.0_build.7"
    assert ChartVersion.from_tag("1.0.0_build.7") == version


def test_update_moves_the_pin_to_the_newest_release_in_its_major(workloads: FakeRegistry) -> None:
    """Pre-releases and higher majors are not candidates; the newest same-major release wins."""
    workloads.publish("demo", "1.2.0", {"values.yaml": "key: newest\n"})
    workloads.publish("demo", "1.3.0-dev.4")
    workloads.publish("demo", "2.0.0")

    result = repository.update_pins()

    assert result["success"] is True
    assert result["updated"] is True
    assert result["charts"] == [
        {"workload": "demo", "old": "1.0.0", "new": "1.2.0", "newer_major": "2.0.0", "has_release": True}
    ]
    assert _fetched_values(workloads) == "key: newest\n"
    assert repository.read_pins() == {"demo": ChartVersion.parse("1.2.0")}


def test_update_keeps_the_pin_file_header(workloads: FakeRegistry) -> None:
    pin_file = workloads.write_pins(f"{COPYRIGHT_HEADER}#\n# A note for maintainers.\n\ndemo: 1.0.0\n")

    assert repository.update_pins()["success"] is True

    assert pin_file.read_text(encoding="utf-8") == f"{COPYRIGHT_HEADER}#\n# A note for maintainers.\n\ndemo: 1.1.0\n"


def test_update_moves_a_pre_release_pin_to_its_release(workloads: FakeRegistry) -> None:
    workloads.publish("dev-only", "0.1.0-dev.5")
    workloads.publish("dev-only", "0.1.0")
    workloads.write_pins("dev-only: 0.1.0-dev.5\n")

    result = repository.update_pins()

    assert result["success"] is True
    assert result["charts"][0]["new"] == "0.1.0"


def test_update_keeps_a_pin_when_no_release_is_published(workloads: FakeRegistry) -> None:
    """Only pre-releases exist: the pin stays explicit rather than drifting to a dev build."""
    workloads.publish("dev-only", "0.1.0-dev.5")
    workloads.publish("dev-only", "0.1.0-dev.6")
    pin_file = workloads.write_pins("dev-only: 0.1.0-dev.5\n")

    result = repository.update_pins()

    assert result["success"] is True
    assert result["updated"] is False
    assert result["charts"] == [
        {"workload": "dev-only", "old": "0.1.0-dev.5", "new": "0.1.0-dev.5", "newer_major": None, "has_release": False}
    ]
    assert pin_file.read_text(encoding="utf-8") == "dev-only: 0.1.0-dev.5\n"


def test_update_reports_when_already_at_the_newest_release(workloads: FakeRegistry) -> None:
    workloads.write_pins(f"{COPYRIGHT_HEADER}\ndemo: 1.1.0\n")

    result = repository.update_pins()

    assert result["success"] is True
    assert result["updated"] is False
    assert _fetched_version(workloads) == "1.1.0"


def test_a_failed_update_leaves_the_pin_file_untouched(workloads: FakeRegistry) -> None:
    pin_file = workloads.write_pins(f"{COPYRIGHT_HEADER}\ndemo: 1.0.0\nmissing: 1.0.0\n")
    before = pin_file.read_text(encoding="utf-8")

    result = repository.update_pins()

    assert result["success"] is False
    assert "silogenai/missing" in result["message"]
    assert pin_file.read_text(encoding="utf-8") == before


def test_an_update_whose_pins_cannot_be_saved_keeps_the_previous_charts(
    workloads: FakeRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The charts and the pin file move together, so registration never sees charts newer than their pins."""
    assert repository.initialize()["success"] is True
    pin_file = workloads.package_dir / "CHART_VERSIONS.yaml"
    before = pin_file.read_text(encoding="utf-8")

    def _read_only(_pins: object) -> None:
        raise PermissionError("pin file is read-only")

    monkeypatch.setattr(repository, "_write_pins", _read_only)

    result = repository.update_pins()

    assert result["success"] is False
    assert "read-only" in result["message"]
    assert _fetched_version(workloads) == "1.0.0"
    assert pin_file.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("operation", [repository.initialize, repository.update_pins])
def test_a_swap_that_fails_keeps_the_previous_charts_and_pins(
    workloads: FakeRegistry, monkeypatch: pytest.MonkeyPatch, operation: Callable[[], dict[str, Any]]
) -> None:
    """Moving the new tree into place can fail after the old one is moved aside; the old one must come back."""
    assert repository.initialize()["success"] is True
    pin_file = workloads.package_dir / "CHART_VERSIONS.yaml"
    before = pin_file.read_text(encoding="utf-8")
    rename = Path.rename
    failures = iter([OSError("tree is locked")])

    def _rename_failing_once_into_place(self: Path, target: Path) -> Path:
        if Path(target) == workloads.workloads_dir and (error := next(failures, None)):
            raise error
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", _rename_failing_once_into_place)

    result = operation()

    assert result["success"] is False
    assert "tree is locked" in result["message"]
    assert _fetched_version(workloads) == "1.0.0"
    assert pin_file.read_text(encoding="utf-8") == before
    leftovers = [p.name for p in workloads.workloads_dir.parent.iterdir() if p.name.startswith(".ai-workloads-")]
    assert leftovers == []


def test_a_successful_swap_leaves_no_previous_tree_behind(workloads: FakeRegistry) -> None:
    assert repository.initialize()["success"] is True

    assert repository.update_pins()["success"] is True

    assert _fetched_version(workloads) == "1.1.0"
    leftovers = [p.name for p in workloads.workloads_dir.parent.iterdir() if p.name.startswith(".ai-workloads-")]
    assert leftovers == []


def test_update_leaves_conflict_markers_when_upstream_changed_a_patched_line(
    workloads: FakeRegistry, tmp_path: Path
) -> None:
    """The previous baseline is kept, so a patch made against it can still be three-way merged.

    Without that history git rejects the patch outright and leaves nothing to resolve,
    which is not the workflow 'wm update' promises.
    """
    workloads.publish("demo", "1.0.0", {"values.yaml": "a: 1\nkey: upstream\nb: 2\n"})
    workloads.publish("demo", "1.1.0", {"values.yaml": "a: 1\nkey: changed-upstream\nb: 2\n"})
    assert repository.initialize()["success"] is True

    values_file = workloads.workloads_dir / "workloads" / "demo" / "helm" / "values.yaml"
    values_file.write_text("a: 1\nkey: patched\nb: 2\n")
    patches_dir = tmp_path / "patches"
    patches_dir.mkdir()
    with git.Repo(workloads.workloads_dir) as repo:
        (patches_dir / "demo.patch").write_text(repo.git.diff() + "\n")

    assert repository.update_pins()["success"] is True
    results = patches.apply_patches()

    assert results[0]["success"] is False
    assert "<<<<<<<" in values_file.read_text()


def test_status_reports_matching_pins(workloads: FakeRegistry) -> None:
    workloads.publish("demo", "1.0.0", revision="feed123")
    assert repository.initialize()["success"] is True

    status = repository.get_repo_status()

    assert status["pin_error"] is None
    assert status["charts"] == [{"workload": "demo", "pinned": "1.0.0", "fetched": "1.0.0", "revision": "feed123"}]
    assert status["is_dirty"] is False


def test_status_reports_a_pin_that_moved_ahead_of_the_tree(workloads: FakeRegistry) -> None:
    assert repository.initialize()["success"] is True
    workloads.write_pins(f"{COPYRIGHT_HEADER}\ndemo: 1.1.0\n")

    status = repository.get_repo_status()

    assert status["charts"][0]["pinned"] == "1.1.0"
    assert status["charts"][0]["fetched"] == "1.0.0"


def test_status_reports_a_broken_pin_file_without_losing_the_tree(workloads: FakeRegistry) -> None:
    """A broken pin file degrades the pinned column only, not the whole status."""
    assert repository.initialize()["success"] is True
    (workloads.package_dir / "CHART_VERSIONS.yaml").write_bytes(b"# header\n\xff\xfe\xfd\n")

    status = repository.get_repo_status()

    assert "error" not in status
    assert "Could not read pin file" in status["pin_error"]
    assert status["charts"] == [{"workload": "demo", "pinned": None, "fetched": "1.0.0", "revision": "abc1234"}]


def test_status_reports_an_uninitialized_tree(workloads: FakeRegistry) -> None:
    assert repository.get_repo_status() == {"error": "Workloads not initialized"}


def test_registry_client_follows_tag_pagination() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("last") == "1.0.0":
            return httpx.Response(200, json={"tags": ["1.1.0"]})
        return httpx.Response(
            200,
            json={"tags": ["1.0.0"]},
            headers={"Link": '</v2/silogenai/demo/tags/list?n=1&last=1.0.0>; rel="next"'},
        )

    with registry.RegistryClient(REGISTRY_HOST, transport=httpx.MockTransport(handle)) as client:
        assert client.list_tags("silogenai/demo") == ["1.0.0", "1.1.0"]


def test_registry_client_sends_credentials_to_the_token_realm(workloads: FakeRegistry) -> None:
    transport = httpx.MockTransport(workloads.handle)
    with registry.RegistryClient(REGISTRY_HOST, "robot", "secret", transport=transport) as client:
        client.list_tags("silogenai/demo")

    assert workloads.token_requests[0].headers["Authorization"] == f"Basic {base64.b64encode(b'robot:secret').decode()}"
    assert workloads.token_requests[0].url.params["scope"] == "repository:silogenai/demo:pull"


def test_registry_client_names_missing_credentials_when_a_chart_cannot_be_read(workloads: FakeRegistry) -> None:
    """A private chart and a missing one look the same on Docker Hub, so the hint covers both."""
    with registry.RegistryClient(REGISTRY_HOST, transport=httpx.MockTransport(workloads.handle)) as client:
        with pytest.raises(registry.RegistryError, match="WM_REGISTRY_USERNAME"):
            client.list_tags("silogenai/missing")


def test_registry_client_rejects_a_chart_that_does_not_match_its_digest(workloads: FakeRegistry) -> None:
    archive = build_chart_archive("demo", "1.0.0", {})
    workloads.archives["silogenai/demo"]["1.0.0"] = archive
    digest = f"sha256:{hashlib.sha256(archive).hexdigest()}"
    workloads.blobs[digest] = b"tampered"

    with registry.RegistryClient(REGISTRY_HOST, transport=httpx.MockTransport(workloads.handle)) as client:
        with pytest.raises(registry.RegistryError, match="does not match its digest"):
            client.pull_chart("silogenai/demo", "1.0.0")


def test_registry_client_renews_a_token_the_registry_stops_accepting() -> None:
    """A token cached early in a long run expires, which must not read as a missing chart."""
    accepted: set[str] = set()
    issued = itertools.count()

    def handle(request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith(TOKEN_REALM):
            token = f"token-{next(issued)}"
            accepted.add(token)
            return httpx.Response(200, json={"token": token})
        if request.headers.get("Authorization", "").removeprefix("Bearer ") not in accepted:
            return httpx.Response(401, headers={"WWW-Authenticate": f'Bearer realm="{TOKEN_REALM}"'})
        return httpx.Response(200, json={"tags": ["1.0.0"]})

    with registry.RegistryClient(REGISTRY_HOST, transport=httpx.MockTransport(handle)) as client:
        assert client.list_tags("silogenai/demo") == ["1.0.0"]
        accepted.clear()
        assert client.list_tags("silogenai/demo") == ["1.0.0"]


def test_registry_client_answers_a_basic_challenge_with_its_credentials() -> None:
    expected = f"Basic {base64.b64encode(b'robot:secret').decode()}"

    def handle(request: httpx.Request) -> httpx.Response:
        if request.headers.get("Authorization") != expected:
            return httpx.Response(401, headers={"WWW-Authenticate": f'Basic realm="{REGISTRY_HOST}"'})
        return httpx.Response(200, json={"tags": ["1.0.0"]})

    with registry.RegistryClient(REGISTRY_HOST, "robot", "secret", transport=httpx.MockTransport(handle)) as client:
        assert client.list_tags("silogenai/demo") == ["1.0.0"]


def _challenging(www_authenticate: str, token_response: httpx.Response | None = None) -> httpx.MockTransport:
    """A registry that challenges every request, with a token realm answering ``token_response``."""

    def handle(request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith(TOKEN_REALM) and token_response is not None:
            return token_response
        return httpx.Response(401, headers={"WWW-Authenticate": www_authenticate})

    return httpx.MockTransport(handle)


@pytest.mark.parametrize(
    ("transport", "error"),
    [
        (_challenging(f'Basic realm="{REGISTRY_HOST}"'), "requires credentials"),
        (_challenging('Negotiate realm="corp"'), "unsupported authentication scheme 'Negotiate'"),
        (_challenging(f'Bearer service="{REGISTRY_HOST}"'), "without a token realm"),
        (_challenging(f'Bearer realm="{TOKEN_REALM}"', httpx.Response(500)), "token request .* returned 500"),
        (_challenging(f'Bearer realm="{TOKEN_REALM}"', httpx.Response(200, json={})), "carried no token"),
        (httpx.MockTransport(lambda _: httpx.Response(500)), "returned 500"),
    ],
)
def test_registry_client_reports_a_registry_it_cannot_authenticate_with(
    transport: httpx.MockTransport, error: str
) -> None:
    with registry.RegistryClient(REGISTRY_HOST, transport=transport) as client:
        with pytest.raises(registry.RegistryError, match=error):
            client.list_tags("silogenai/demo")


def _layer(digest: str = f"sha256:{'0' * 64}") -> dict[str, str]:
    return {"mediaType": registry.HELM_CHART_LAYER_MEDIA_TYPE, "digest": digest}


@pytest.mark.parametrize(
    ("layers", "error"),
    [
        ([], r"not a Helm chart \(found 0 chart layers\)"),
        ([{"mediaType": "application/vnd.oci.image.layer.v1.tar", "digest": "sha256:0"}], "found 0 chart layers"),
        ([_layer(), _layer()], "found 2 chart layers"),
        ([_layer(f"sha512:{'0' * 128}")], "unsupported digest algorithm 'sha512'"),
    ],
)
def test_registry_client_refuses_a_manifest_that_is_not_a_single_verifiable_chart(
    layers: list[dict[str, str]], error: str
) -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"layers": layers}))
    with registry.RegistryClient(REGISTRY_HOST, transport=transport) as client:
        with pytest.raises(registry.RegistryError, match=error):
            client.pull_chart("silogenai/demo", "1.0.0")
