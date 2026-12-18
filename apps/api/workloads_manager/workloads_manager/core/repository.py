# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Fetch the pinned workload charts into a local tree that patches are applied to."""

import contextlib
import io
import os
import re
import shutil
import stat
import tarfile
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self

import git
import yaml
from loguru import logger

from .. import config
from . import registry

PIN_FILE_NAME = "CHART_VERSIONS.yaml"
# Holds the pristine charts that patches are created against. Fixed rather than configurable:
# the tree carries its history across rebuilds, so a renamed branch would not exist in it.
BASELINE_BRANCH = "main"

_REVISION_ANNOTATION = "org.opencontainers.image.revision"
# Marks a tree this tool built, as opposed to a checkout of the old ai-workloads monorepo.
_MANAGED_TREE_SECTION, _MANAGED_TREE_OPTION = "workloads-manager", "baseline"
_BASELINE_IDENTITY = {
    "GIT_AUTHOR_NAME": "workloads-manager",
    "GIT_AUTHOR_EMAIL": "workloads-manager@example.com",
    "GIT_COMMITTER_NAME": "workloads-manager",
    "GIT_COMMITTER_EMAIL": "workloads-manager@example.com",
}

# Workloads are pinned by their published chart name, which also names their directory and
# registry repository.
_WORKLOAD_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_SEMVER_PATTERN = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?"
    r"(?:\+[0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*)?$"
)


class WorkloadsPinError(Exception):
    """The pinned chart versions could not be determined or fetched."""


@dataclass(frozen=True)
class ChartVersion:
    """A strict semantic version, as upstream's chart pipeline enforces."""

    major: int
    minor: int
    patch: int
    prerelease: str | None
    text: str

    @classmethod
    def parse(cls, text: str) -> Self | None:
        match = _SEMVER_PATTERN.match(text)
        if not match:
            return None
        major, minor, patch, prerelease = match.groups()
        return cls(int(major), int(minor), int(patch), prerelease, text)

    @classmethod
    def from_tag(cls, tag: str) -> Self | None:
        # OCI tags cannot contain "+", so Helm publishes build metadata with "_" instead.
        return cls.parse(tag.replace("_", "+"))

    @property
    def tag(self) -> str:
        return self.text.replace("+", "_")

    @property
    def core(self) -> tuple[int, int, int]:
        return self.major, self.minor, self.patch

    @property
    def is_release(self) -> bool:
        return self.prerelease is None

    def supersedes(self, other: "ChartVersion") -> bool:
        """Whether this release takes precedence over ``other``.

        Only releases are ever update candidates, so two pre-release identifiers never
        need comparing: a release outranks any pre-release of the same core version.
        """
        return self.core > other.core or (self.core == other.core and not other.is_release)

    def __str__(self) -> str:
        return self.text


def chart_repository(workload: str) -> str:
    """Registry repository a workload's chart is published to."""
    return f"{config.REGISTRY_NAMESPACE}/{workload}"


def _pin_file() -> Path:
    return Path(config.PACKAGE_DIR) / PIN_FILE_NAME


def read_pins() -> dict[str, ChartVersion]:
    """Read the exact chart version pinned for each workload.

    There is deliberately no fallback: any default, such as the newest tag, is
    indistinguishable from a valid pin, so downstream patching and image builds would
    silently run against charts nobody chose.
    """
    pin_file = _pin_file()
    try:
        # The encoding is pinned rather than taken from the locale so that whether a
        # pin file decodes at all does not depend on the environment the CLI runs in.
        content = pin_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        # UnicodeDecodeError is a ValueError, not an OSError, so it needs naming
        # explicitly or a corrupted pin file escapes this function unwrapped.
        raise WorkloadsPinError(f"Could not read pin file {pin_file}: {e}") from e

    try:
        pins = yaml.safe_load(content)
    except yaml.YAMLError as e:
        raise WorkloadsPinError(f"Pin file {pin_file} is not valid YAML: {e}") from e
    if not pins:
        raise WorkloadsPinError(f"Pin file {pin_file} pins no charts")
    if not isinstance(pins, dict):
        raise WorkloadsPinError(f"Pin file {pin_file} must map workload names to chart versions")

    versions = {}
    for workload, value in pins.items():
        if not isinstance(workload, str) or not _WORKLOAD_NAME_PATTERN.match(workload):
            raise WorkloadsPinError(f"Pin file {pin_file} contains '{workload}', not a workload name")
        # YAML reads an unquoted 1.0 as a float, which can never be a full semantic version.
        version = ChartVersion.parse(value) if isinstance(value, str) else None
        if version is None:
            raise WorkloadsPinError(f"Pin file {pin_file} pins {workload} to '{value}', not a semantic version")
        versions[workload] = version
    return versions


def _write_pins(pins: Mapping[str, ChartVersion]) -> None:
    """Rewrite the pin file, keeping the comment block it opens with."""
    pin_file = _pin_file()
    header_lines = []
    for line in pin_file.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            break
        header_lines.append(line)
    header = "\n".join(header_lines).strip("\n")

    body = "".join(f"{workload}: {version}\n" for workload, version in sorted(pins.items()))
    staged = pin_file.with_name(f".{pin_file.name}.tmp")
    try:
        staged.write_text(f"{header}\n\n{body}" if header else body, encoding="utf-8")
        staged.replace(pin_file)
    finally:
        staged.unlink(missing_ok=True)


def _remove_tree(path: Path) -> None:
    def _make_writable_and_retry(function: Callable[[str], object], target: str, _exc: BaseException) -> None:
        # Git marks its object files read-only, which Windows refuses to delete.
        os.chmod(target, stat.S_IWRITE)
        function(target)

    shutil.rmtree(path, onexc=_make_writable_and_retry)


def _unpack_chart(archive: bytes, chart_name: str, destination: Path) -> None:
    """Unpack a packaged chart into ``destination``, dropping the archive's top-level directory."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as scratch:
        try:
            with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
                # The "data" filter refuses absolute paths, links out of the archive and device files.
                tar.extractall(scratch, filter="data")
        except (tarfile.TarError, OSError) as e:
            raise WorkloadsPinError(f"Chart archive {chart_name} could not be unpacked: {e}") from e

        entries = sorted(entry.name for entry in Path(scratch).iterdir())
        if entries != [chart_name]:
            raise WorkloadsPinError(
                f"Chart archive {chart_name} should hold a single '{chart_name}' directory, found {entries}"
            )
        (Path(scratch) / chart_name).rename(destination)


def _carry_over_history(previous: Path, staging: Path) -> None:
    """Seed the new tree with the previous tree's history, when this tool built it.

    ``git apply --3way`` can only merge a patch whose base blob is in the repository.
    Keeping the previous baseline is what lets ``wm update`` leave conflict markers to
    resolve by hand instead of rejecting a patch outright. Any other checkout is left
    behind: its history is unrelated to these charts.
    """
    try:
        with git.Repo(previous) as repo, repo.config_reader() as reader:
            managed = reader.get_value(_MANAGED_TREE_SECTION, _MANAGED_TREE_OPTION, default=False)
    except (git.InvalidGitRepositoryError, git.NoSuchPathError):
        return
    if managed:
        shutil.copytree(previous / ".git", staging / ".git")


def _commit_baseline(tree: Path, pins: Mapping[str, ChartVersion]) -> None:
    """Commit the pristine charts to the baseline branch that patches are created against."""
    is_new = not (tree / ".git").is_dir()
    repo = git.Repo.init(tree, initial_branch=BASELINE_BRANCH) if is_new else git.Repo(tree)
    # Closing the repo stops the git processes it keeps running inside the tree, which
    # would otherwise stop Windows from moving the tree into place.
    with repo:
        if is_new:
            with repo.config_writer() as writer:
                writer.set_value(_MANAGED_TREE_SECTION, _MANAGED_TREE_OPTION, "true")

        repo.git.add(A=True)
        if repo.head.is_valid() and not repo.is_dirty(index=True, working_tree=False, untracked_files=False):
            return

        message = "Pinned workload charts\n\n" + "".join(f"{w} {v}\n" for w, v in sorted(pins.items()))
        with repo.git.custom_environment(**_BASELINE_IDENTITY):
            repo.git.commit("--quiet", "--no-verify", "--no-gpg-sign", "-m", message)


def _swap_in(new_tree: Path, workloads_dir: Path, after_swap: Callable[[], None] | None) -> None:
    """Move ``new_tree`` into place, keeping the previous tree until ``after_swap`` has succeeded.

    On any failure the previous tree is put back and ``new_tree`` is returned to its own path,
    so the caller's cleanup of ``new_tree`` never touches the charts in use.
    """
    previous = new_tree.with_name(f"{new_tree.name}-previous") if workloads_dir.exists() else None
    if previous is not None:
        workloads_dir.rename(previous)
    try:
        new_tree.rename(workloads_dir)
        if after_swap is not None:
            after_swap()
    except BaseException as swap_error:
        try:
            if not new_tree.exists() and workloads_dir.exists():
                workloads_dir.rename(new_tree)
            if previous is not None:
                previous.rename(workloads_dir)
        except OSError as restore_error:
            raise RuntimeError(
                f"Could not restore the previous workloads tree, it is left at {previous}: {restore_error}"
            ) from swap_error
        raise

    if previous is not None:
        try:
            _remove_tree(previous)
        except OSError as e:
            logger.warning(f"Could not remove the previous workloads tree at {previous}: {e}")


def _build_tree(pins: Mapping[str, ChartVersion], after_swap: Callable[[], None] | None = None) -> None:
    """Replace the workloads tree with the pinned charts.

    The new tree is assembled next to the existing one and only swapped in once every
    chart has been fetched, so a failed pull leaves the previous tree usable. ``after_swap``
    runs once the new tree is in place; if it or the swap fails, the previous tree is restored.
    """
    workloads_dir = Path(config.WORKLOADS_DIR)
    workloads_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{workloads_dir.name}-", dir=workloads_dir.parent))
    try:
        with registry.connect() as client:
            for workload, version in sorted(pins.items()):
                repository = chart_repository(workload)
                logger.info(f"Pulling {repository}:{version.tag}")
                archive = client.pull_chart(repository, version.tag)
                _unpack_chart(archive, workload, staging / "workloads" / workload / "helm")

        _carry_over_history(workloads_dir, staging)
        _commit_baseline(staging, pins)
        _swap_in(staging, workloads_dir, after_swap)
    except BaseException:
        with contextlib.suppress(OSError):
            _remove_tree(staging)
        raise


def initialize() -> dict[str, Any]:
    """Rebuild the workloads tree from the chart versions in the pin file.

    Local edits to the tree are discarded. A pin that cannot be read, parsed or pulled
    reports success=False rather than settling for another version, because the vendored
    patches are only meaningful against the pinned charts.
    """
    try:
        pins = read_pins()
        _build_tree(pins)
    except Exception as e:
        return {"success": False, "message": f"Failed to initialize workloads: {e}"}

    return {
        "success": True,
        "message": "Workloads initialized",
        "charts": {workload: str(version) for workload, version in sorted(pins.items())},
    }


def update_pins() -> dict[str, Any]:
    """Move each pin to the newest release in its major version, then rebuild the tree.

    Pre-releases are never selected: upstream publishes a "-dev.N" build for every pull
    request, merged or not. A release in a higher major version is only reported,
    because upstream bumps the major version for changes that break consumers.
    """
    try:
        pins = read_pins()
        updated: dict[str, ChartVersion] = {}
        charts = []
        with registry.connect() as client:
            for workload, current in sorted(pins.items()):
                tags = client.list_tags(chart_repository(workload))
                releases = [v for v in map(ChartVersion.from_tag, tags) if v is not None and v.is_release]
                candidates = [v for v in releases if v.major == current.major and v.supersedes(current)]
                newer_majors = [v for v in releases if v.major > current.major]

                updated[workload] = max(candidates, key=lambda v: v.core, default=current)
                newer_major = max(newer_majors, key=lambda v: v.core, default=None)
                charts.append(
                    {
                        "workload": workload,
                        "old": str(current),
                        "new": str(updated[workload]),
                        "newer_major": str(newer_major) if newer_major else None,
                        "has_release": bool(releases),
                    }
                )

        # The pins are saved as part of the swap, so a failure at either step restores the
        # previous charts and leaves the pin file as it was: the two never disagree.
        _build_tree(updated, after_swap=(lambda: _write_pins(updated)) if updated != pins else None)
    except Exception as e:
        return {"success": False, "message": f"Failed to update workloads: {e}", "updated": False}

    changed = updated != pins
    return {
        "success": True,
        "message": f"{_pin_file().name} updated" if changed else "Charts already at their newest releases",
        "updated": changed,
        "charts": charts,
    }


def check_directories() -> dict[str, Any]:
    """Check if the workloads and patches directories exist."""
    workloads_dir = Path(config.WORKLOADS_DIR)
    patches_dir = Path(config.PATCHES_DIR)

    return {
        "workloads_repo_exists": workloads_dir.exists(),
        "patches_dir_exists": patches_dir.exists(),
    }


def _read_fetched_chart(chart_yaml: Path) -> tuple[str | None, str | None]:
    """Return the version and source revision of a chart in the tree."""
    try:
        chart = yaml.safe_load(chart_yaml.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return None, None
    if not isinstance(chart, dict):
        return None, None
    annotations = chart.get("annotations")
    version = chart.get("version")
    revision = annotations.get(_REVISION_ANNOTATION) if isinstance(annotations, dict) else None
    return (str(version) if version is not None else None), (str(revision) if revision is not None else None)


def get_repo_status() -> dict[str, Any]:
    """Report each workload's pinned chart version next to the version in the tree.

    Returns a dict with an 'error' key instead when the tree cannot be inspected.
    """
    workloads_dir = Path(config.WORKLOADS_DIR)

    try:
        if not (workloads_dir / ".git").exists():
            return {"error": "Workloads not initialized"}

        try:
            pins = {workload: str(version) for workload, version in read_pins().items()}
            pin_error = None
        except WorkloadsPinError as e:
            # A broken pin file degrades the pinned column only, not the rest of the status.
            pins, pin_error = {}, str(e)

        fetched = {
            chart_yaml.parent.parent.name: _read_fetched_chart(chart_yaml)
            for chart_yaml in workloads_dir.glob("workloads/*/helm/Chart.yaml")
        }
        charts = [
            {
                "workload": workload,
                "pinned": pins.get(workload),
                "fetched": fetched.get(workload, (None, None))[0],
                "revision": fetched.get(workload, (None, None))[1],
            }
            for workload in sorted(pins.keys() | fetched.keys())
        ]

        with git.Repo(workloads_dir) as repo:
            return {
                "charts": charts,
                "pin_error": pin_error,
                "is_dirty": repo.is_dirty(),
                "untracked_files": repo.untracked_files,
            }

    except Exception as e:
        logger.error(f"Error getting workloads status: {e}")
        return {"error": str(e)}
