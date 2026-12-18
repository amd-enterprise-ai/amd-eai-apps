# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""
Dynamic test case generator for AIM catalog testing.
Uses Robot Framework Listener API v3 to create test cases at runtime.

This module generates end-to-end tests for each AIM model in the catalog.
For each model, it creates a sequence of tests:
1. Deploy the AIM
2. Verify deployment reaches Running state
3. Run inference tests
4. Verify metrics are available
5. Undeploy the AIM

Models are auto-discovered from the cluster's /v1/inference/models endpoint,
filtered to only Ready AIMs. An optional plain text name file can limit which
models are tested (one name per line, matched against model_name).
"""

import base64
import json
import os
import re
import subprocess
from pathlib import Path

from aim_catalog_test_ids import AIM_CATALOG_DISCOVERY_TEST_NAME, AIM_CATALOG_TEST_NAMES_BY_ROLE
from aim_profile_support import has_no_supported_profiles
from packaging.version import InvalidVersion, Version

# Import robot.api.logger only when running under Robot Framework
try:
    from robot.api import logger
except ImportError:
    # Fallback logger for testing outside Robot Framework
    class FallbackLogger:
        def info(self, msg):
            print(f"INFO: {msg}")

        def debug(self, msg):
            print(f"DEBUG: {msg}")

        def warn(self, msg):
            print(f"WARN: {msg}")

    logger = FallbackLogger()


# Patterns for scrubbing credentials out of Robot Framework log messages.
# RequestsLibrary logs every request's headers (and the session headers on
# creation) at INFO via robot.api.logger, which persists the bearer token into
# output.xml / log.html. These redact the token before it reaches the artifact.
#
# The bearer class is RFC 6750's token68 in full -- ALPHA / DIGIT / "-" / "." /
# "_" / "~" / "+" / "/" then any "=" padding. A class missing even one of those
# characters truncates the match at it and leaves the rest of the token in the
# artifact, which is worse than not matching at all: the line looks redacted.
_BEARER_TOKEN_RE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/\-]+=*")
# A JWT is header.payload.signature, each base64url. Candidates are found by shape and then
# CONFIRMED BY DECODING: a token is redacted only when its first two segments both decode
# to a JSON object, which is what makes it a JWT.
#
# Deciding by shape alone is not an option in either direction. Anchoring on an "eyJ"
# prefix (`{"` encoded) assumes the JSON is serialised compactly, and JSON tolerates
# whitespace -- a header or payload written `{\n"alg":...}` encodes to "ew"/"IHsi" and
# would survive in the artifact. Dropping the anchor instead matches bare dotted
# base64url, which is the shape of ordinary log text: hostnames, version numbers and
# dotted module paths would all be blanked out of the artifact this exists to protect.
# Decoding costs a couple of base64 attempts on a candidate and decides exactly.
# The lookbehind is a performance guard, not a matching change: without a left boundary the
# scan restarts at every offset inside a long unbroken run of base64url characters, which is
# quadratic in the length of that run. This runs from the log_message hook, so it is paid on
# every log message, and a single long base64 blob measured 4.6s at 16k characters against
# 0.0007s with the boundary.
#
# The candidate therefore starts only at a run boundary, which means a JWT GLUED to
# preceding base64url characters (`trace7eyJhbGci...`) is not itself the start of a match.
# `_redact_if_jwt` handles that by walking offsets inside the candidate, so the boundary
# costs nothing in coverage. For that walk to be able to see a whole token, the candidate
# has to span every dotted segment in the run rather than stopping after three: a pattern
# ending at the second dot leaves the signature outside the match, and the walk can then
# never find three segments. Fuzzed over 30k inputs, a third carrying a real JWT spliced in
# at a random offset: zero leaks and zero over-redaction.
_JWT_CANDIDATE_RE = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{2,}(?:\.[A-Za-z0-9_-]*){2,}")
_REDACTED = "<REDACTED>"
# How far back a token's header may start from the dot that ends it. This bounds the
# backwards header search, which is otherwise quadratic in the length of the segment the
# token is glued to. It caps the HEADER, not the glue: the search runs backwards from the
# dot, so however long the run in front of a token is, its own header still ends at that
# dot. What the cap gives up is a token whose JOSE header itself exceeds this many
# base64url characters -- an `x5c` certificate chain is the realistic way to get one -- and
# such a token is still redacted whenever it appears after `Bearer`, which is the path that
# actually persists credentials.
_MAX_GLUED_PREFIX = 512


def _encodes_json_object(segment):
    """True when a base64url segment decodes to a JSON object, as a JWT's first two do."""
    try:
        decoded = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
        return isinstance(json.loads(decoded.decode("utf-8")), dict)
    except Exception:  # noqa: BLE001 - any decode/parse failure just means "not a JWT"
        return False


def redact_sensitive(text):
    """Redact bearer tokens and JWTs from a log string.

    Handles the ``Authorization: Bearer <token>`` header line and the header-dict repr
    (``{'Authorization': 'Bearer <token>'}``) that RequestsLibrary emits — the path that
    actually persists credentials into output.xml — plus a bare JWT elsewhere in the
    message. The bearer scheme word is kept so logs stay readable; only the secret is
    replaced. Returns the input unchanged when it holds no credentials.

    Scope is deliberately bearer and JWT, not "credentials" in general: ``Basic``,
    ``x-api-key`` and query-string tokens are not handled here.

    Coverage is also AIWB-only, which is a placement limit rather than a design one. The
    hook reaches every suite in an AIWB run because this listener is registered in
    ``apps/api/aiwb/specs/arguments.txt``; ``apps/api/airm/specs/arguments.txt`` registers
    only ``TestResultsHelper``, so AIRM runs still persist bearer tokens into their
    output.xml. Closing that means a small shared listener under ``testing/libraries``
    registered by both argument files -- a change to a shared tree this file's own suite
    does not own, so it is left as a follow-up rather than widened into here. Read this as
    protecting AIWB artifacts, not the repository's.
    """
    if not text:
        return text
    redacted = _BEARER_TOKEN_RE.sub(rf"\1{_REDACTED}", text)
    return _JWT_CANDIDATE_RE.sub(_redact_if_jwt, redacted)


def _redact_if_jwt(match):
    """Redact the JWT inside a candidate, wherever in it the token actually starts.

    A candidate begins at a run boundary, so a token glued to preceding base64url
    characters starts partway in. Finding it and keeping the characters before it is what
    stops a glued token from being returned verbatim -- returning the whole candidate
    unchanged leaked it in full.

    Driven by the dot positions rather than by walking every offset. A JWT's payload is
    whatever sits between two consecutive dots, so each dot pair is one cheap decode; only
    when that payload really is a JSON object does the header get searched backwards for
    the token's start. Ordinary dotted text therefore costs one decode per dot and stops.

    The obvious formulation -- re-splitting ``candidate[offset:]`` at every offset -- reads
    as linear because the offsets across non-overlapping candidates sum to the message
    length, but each slice COPIES the remainder, so it is quadratic in the candidate. On a
    base64url run with a dotted tail that measured 0.21s / 0.72s / 2.60s at 8k / 16k / 32k,
    reintroducing most of the scan the run-boundary lookbehind exists to prevent, on a hook
    paid per log message. Indexing the dots is 0.0004s / 0.0010s / 0.0018s on the same input.
    """
    candidate = match.group(0)
    dots = [index for index, character in enumerate(candidate) if character == "."]

    for position in range(len(dots) - 1):
        payload_start, payload_end = dots[position], dots[position + 1]
        if not _encodes_json_object(candidate[payload_start + 1 : payload_end]):
            continue
        # The header ends at this dot and begins somewhere in the preceding segment: a
        # glued token starts partway into it, so try each start until one decodes.
        #
        # Bounded by _MAX_GLUED_PREFIX rather than by the segment, because searching the
        # whole segment is quadratic in its length whenever the payload does decode: a long
        # base64url run glued in front of a real token measured 0.09/0.36/0.87/3.49s at
        # 4k/8k/16k/32k, worse than the scan the run-boundary lookbehind exists to prevent.
        # Capped, the same input is flat at ~0.008s. See the constant for what it gives up.
        segment_start = dots[position - 1] + 1 if position else 0
        earliest_start = max(segment_start, payload_start - _MAX_GLUED_PREFIX)
        for header_start in range(earliest_start, payload_start):
            if _encodes_json_object(candidate[header_start:payload_start]):
                # The token ends with its signature, which is the segment after the payload
                # and runs to the next dot or to the end of the candidate. Everything past
                # that dot is a separate field the candidate regex merely swept up, so it is
                # kept: a run like `user.id=X.<jwt>.request_id` stays diagnosable instead of
                # collapsing to `<REDACTED>`.
                #
                # That tail is re-scanned rather than returned verbatim. re.sub resumes
                # AFTER this match, so a second token later in the same run would never be
                # offered to this function again and would survive in clear. The recursion
                # terminates because the tail always starts past the signature's dot.
                signature_end = dots[position + 2] if position + 2 < len(dots) else len(candidate)
                tail = _JWT_CANDIDATE_RE.sub(_redact_if_jwt, candidate[signature_end:])
                return candidate[:header_start] + _REDACTED + tail
    return candidate


def _has_symlink_component(path: Path) -> bool:
    """True when any component the caller supplied (the file or a directory above it) is a symlink.

    Only the supplied components are examined, so a symlinked system directory above a relative
    path (for example macOS ``/var``) does not matter, while an absolute path is checked in full.
    """
    parts = path.parts
    start = 1 if path.is_absolute() else 0
    current = Path(parts[0]) if path.is_absolute() else Path()
    for part in parts[start:]:
        current = current / part
        if current.is_symlink():
            return True
    return False


class AimCatalogGenerator:
    """
    Listener and library that dynamically generates test cases for each AIM model.

    This class serves dual purposes:
    1. Robot Framework Listener - hooks into suite startup to generate tests
    2. Robot Framework Library - provides utility keywords if needed

    Usage in Robot Framework:
        # API mode (default — auto-discover from cluster):
        Library    AimCatalogGenerator    api    full
        # Name filter mode (test only listed models):
        Library    AimCatalogGenerator    config/aim_models.txt    full
    """

    ROBOT_LIBRARY_SCOPE = "GLOBAL"
    ROBOT_LISTENER_API_VERSION = 3
    TEST_TIMEOUT = "100 minutes"

    def __init__(self, model_config_file="api", test_mode="full"):
        """
        Initialize the generator.

        By default, all models are discovered dynamically from the cluster
        API. To test only a subset, provide a plain text file with one
        model name per line (lines starting with # are comments, blank
        lines are ignored). Names are matched against model_name from the API.

        Args:
            model_config_file: "api" (default) for all cluster models, or
                             path to a text file listing model names to test
            test_mode: Test mode to run - 'full', 'smoke', or 'quick'
                      'full' - All tests (deploy, inference, metrics, undeploy)
                      'smoke' - Deploy and basic inference only
                      'quick' - Deploy and undeploy only

        Usage examples:
            # Using Robot Framework variables (RECOMMENDED):
            robot --variable INCLUDE_TAGS:model:aim-qwen-qwen2-5-0-5b-instruct aim_catalog.robot
            robot --variable EXCLUDE_TAGS:requires-hf-token aim_catalog.robot

            # Combine include and exclude:
            robot --variable INCLUDE_TAGS:gpus:1 --variable EXCLUDE_TAGS:requires-hf-token aim_catalog.robot

            # All models:
            robot aim_catalog.robot

            # Test modes:
            robot --variable TEST_MODE:smoke aim_catalog.robot
            robot --variable TEST_MODE:quick aim_catalog.robot
        """
        self.test_mode = test_mode
        self.current_suite = None
        self.models = []
        # Ready AIMs the API returned before any name filter, so a filter that removes them all is
        # told apart from a cluster that has none.
        self.ready_aim_count = 0
        # Filter entries no Ready AIM matches, and those a Ready AIM matches (meaningful when nothing survived,
        # where a match can only have been removed by AIM_VERSION).
        self.filter_not_ready = []
        self.filter_version_excluded = []

        if model_config_file and model_config_file.lower() not in ("api", "none"):
            self.name_filter = self._load_model_names(model_config_file)
            logger.info(f"Loaded {len(self.name_filter)} model names from filter file")
        else:
            self.name_filter = None
            logger.info("No name filter — will use all models from API")

    @staticmethod
    def _load_model_names(source):
        """
        Load model names from a file path or an inline comma-separated list.

        If source is a ``.txt`` path (no ``..`` segment) to an existing file, reads one model name per line
        (lines starting with # are comments, blank lines are ignored).

        Otherwise, source is treated as a comma-separated inline list of model
        names or docker image refs — useful for passing via --variable flag:
            --variable "AIM_CATALOG_FILTER:ghcr.io/silogen/aim-openai-gpt-oss-20b:0.11.0"
            --variable "AIM_CATALOG_FILTER:openai/gpt-oss-20b,openai/gpt-oss-120b"

        Args:
            source: File path or comma-separated inline model spec

        Returns:
            Ordered list of model name strings (source order, duplicates removed)

        Raises:
            FileNotFoundError: If source looks like a file path but the file does not exist
            ValueError: If the source resolves to no names at all

        A source that yields zero names is rejected rather than returned as ``[]``. The
        caller's "no filter" signal is ``None`` (the literal sources ``api``/``none``), and
        an empty list collapses into it at the ``if name_filter:`` test in
        ``_load_models_from_api`` -- so a comment-only filter file or a selector that is all
        separators would silently discover and deploy the ENTIRE Ready catalog, GPUs and
        all, which is the opposite of what naming a selector asks for.
        """
        path = Path(source)
        # Only a ``.txt`` list is ever read as a file, and never through a ``..`` segment. The
        # selector can come from a workflow input, so an existing non-list path such as
        # /proc/self/environ must stay an (unmatched) inline name, not be read line by line.
        # A symlinked file or parent directory can still point outside the checkout, so every
        # existing component of the path must be a real (non-symlink) entry.
        if source.endswith(".txt") and ".." not in path.parts and path.exists() and not _has_symlink_component(path):
            names = []
            seen = set()
            with open(path) as f:
                for line in f:
                    stripped = line.strip()
                    if stripped and not stripped.startswith("#") and stripped not in seen:
                        names.append(stripped)
                        seen.add(stripped)
            if not names:
                raise ValueError(f"Model name filter file lists no model names: {source}")
            return names

        # .txt files that don't exist on disk are almost certainly mistyped paths.
        if source.endswith(".txt"):
            raise FileNotFoundError(f"Model name filter file not found: {source}")

        # Treat as inline comma-separated model names or docker image refs.
        logger.info(f"AIM_CATALOG_FILTER '{source}' is not a file path, treating as inline model spec")
        names = []
        seen = set()
        for name in source.split(","):
            stripped = name.strip()
            if stripped and stripped not in seen:
                names.append(stripped)
                seen.add(stripped)
        if not names:
            raise ValueError(f"AIM_CATALOG_FILTER names no models: {source!r}")
        return names

    @staticmethod
    def _strip_default_registry(image_ref):
        for prefix in ("docker.io/", "index.docker.io/"):
            if image_ref.startswith(prefix):
                return image_ref[len(prefix) :]
        return image_ref

    @staticmethod
    def _parse_image_ref(image_ref):
        """
        Parse a docker image reference into (image_name, version).

        Strips the registry prefix and extracts the image name and tag.
        Works with any registry prefix (ghcr.io/silogen/, amdenterpriseai/, etc.)

        Examples:
            "ghcr.io/silogen/aim-foo:0.11.0"  -> ("aim-foo", "0.11.0")
            "amdenterpriseai/aim-foo:0.10.0"   -> ("aim-foo", "0.10.0")
            "aim-foo:0.11.0"                   -> ("aim-foo", "0.11.0")
        """
        path, _, version = image_ref.rpartition(":")
        image_name = path.split("/")[-1]
        return image_name, version

    def _resolve_api_url(self):
        """
        Resolve the base URL for the cluster API.

        Checks in order:
        1. Robot Framework variable ${AIM_CATALOG_API_URL}
        2. Robot Framework variable ${AIWB_BASE_URL}
        3. Environment variable AIWB_API_URL

        Returns:
            Base URL string (without trailing slash)

        Raises:
            RuntimeError: If no URL source is found
        """
        # Try Robot Framework variables first
        try:
            from robot.libraries.BuiltIn import BuiltIn  # noqa: PLC0415

            builtin = BuiltIn()

            url = builtin.get_variable_value("${AIM_CATALOG_API_URL}")
            if url:
                logger.info(f"Using AIM_CATALOG_API_URL: {url}")
                return url.rstrip("/")

            url = builtin.get_variable_value("${AIWB_BASE_URL}")
            if url:
                logger.info(f"Using AIWB_BASE_URL: {url}")
                return url.rstrip("/")
        except Exception as e:
            logger.debug(f"BuiltIn not available for URL resolution: {e}")

        # Fall back to environment variable
        url = os.environ.get("AIWB_API_URL")
        if url:
            logger.info(f"Using AIWB_API_URL env var: {url}")
            return url.rstrip("/")

        # Discover from cluster Gateway (same approach as deployment.resource)
        url = self._discover_url_from_cluster()
        if url:
            return url

        raise RuntimeError(
            "Cannot resolve API URL for AIM catalog discovery. "
            "Set ${AIM_CATALOG_API_URL}, ${AIWB_BASE_URL}, or AIWB_API_URL environment variable."
        )

    def _discover_url_from_cluster(self):
        """Discover AIWB API URL from the cluster.

        When running inside a Kubernetes pod, uses the internal service DNS which
        avoids routing through the external Gateway (unreachable from in-cluster).
        When running locally, discovers the external URL via the Gateway hostname.
        """
        # Running inside K8s: use internal service DNS directly
        if os.path.exists("/var/run/secrets/kubernetes.io/serviceaccount/token"):
            url = "http://aiwb-api.aiwb.svc.cluster.local:8080"
            logger.info(f"Running in-cluster, using internal service DNS: {url}")
            return url

        # Running locally: discover external URL via kgateway hostname
        try:
            result = subprocess.run(
                [
                    "kubectl",
                    "get",
                    "gateway",
                    "https",
                    "-n",
                    "kgateway-system",
                    "-o",
                    "jsonpath={.spec.listeners[0].hostname}",
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if result.returncode == 0 and result.stdout.strip():
                domain = result.stdout.strip().lstrip("*.")
                url = f"https://aiwbapi.{domain}"
                logger.info(f"Discovered API URL from cluster Gateway: {url}")
                return url
        except Exception as e:
            logger.debug(f"Could not discover URL from cluster: {e}")
        return None

    def _get_auth_token(self):
        """
        Get a bearer token for API authentication.

        Delegates to KubeconfigAuth, which already understands every credential
        source the rest of the suite uses: in-cluster
        KEYCLOAK_* env vars, or password grant from the local kubeconfig.

        ``AIWB_API_TOKEN`` still takes precedence as a manual override.

        Returns:
            Token string or None if no auth available.
        """
        token = os.environ.get("AIWB_API_TOKEN")
        if token:
            logger.debug("Using AIWB_API_TOKEN env var for auth")
            return token

        try:
            from KubeconfigAuth import KubeconfigAuth  # noqa: PLC0415

            return KubeconfigAuth().get_authorization_token()
        except Exception as e:
            logger.debug(f"Could not acquire auth token via KubeconfigAuth: {e}")
            return None

    def _fetch_ready_aim_records(self):
        """Fetch every Ready AIM record from the paginated catalog endpoint."""
        return self._fetch_aim_records("Ready")

    def _fetch_aim_records(self, status_filter):
        """Fetch AIM records from the paginated catalog endpoint; a None filter returns every status."""
        import requests  # noqa: PLC0415

        base_url = self._resolve_api_url()
        url = f"{base_url}/v1/inference/models"
        headers = {}
        token = self._get_auth_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"

        verify_ssl = os.environ.get("VERIFY_SSL", "FALSE").upper() != "FALSE"
        aims = []
        page = 1
        page_size = 100
        while True:
            try:
                response = requests.get(
                    url,
                    headers=headers,
                    params={
                        "page": page,
                        "pageSize": page_size,
                        **({"statusFilter": status_filter} if status_filter else {}),
                    },
                    timeout=90,
                    verify=verify_ssl,
                )
                response.raise_for_status()
            except requests.RequestException as e:
                raise RuntimeError(f"Failed to fetch AIMs from cluster API ({url}): {e}") from e

            try:
                data = response.json()
            except ValueError as e:
                raise RuntimeError(f"API returned non-JSON response from {url}: {response.text[:200]}") from e

            page_aims = data.get("data", [])
            aims.extend(page_aims)
            pagination = data.get("pagination") or {}
            total = pagination.get("total")
            if (
                not pagination
                or not page_aims
                or (total is not None and len(aims) >= total)
                or len(page_aims) < page_size
            ):
                break
            page += 1

        logger.info(f"API returned {len(aims)} {status_filter or 'AIM'} records across {page} page(s)")
        return aims

    def resolve_ready_aim(self, image_name):
        """
        Return the exact Ready AIM and normalized model metadata for an image name.

        The selector is matched on the tag/digest-free basename, so a short name can
        never resolve to a different image that merely shares its prefix. A selector
        that pins a version resolves to exactly that version; a bare name follows the
        catalog's highest-version rule, matching how discovery deduplicates models.
        """
        selected_basename = self._extract_image_name(image_name, image_name)
        selected_version = self._extract_version(image_name)

        matches = []
        for aim in self._fetch_ready_aim_records():
            docker_image = aim.get("image_reference", aim.get("spec", {}).get("image", ""))
            resource_name = aim.get("resource_name", aim.get("metadata", {}).get("name", ""))
            if self._extract_image_name(docker_image, resource_name) != selected_basename:
                continue
            model = self._map_aim_to_model(aim)
            if selected_version and model["version"] != selected_version:
                continue
            matches.append((aim, model))

        # The same name and tag can be published under several orgs: prefer the record whose image is
        # exactly the selected ref, and otherwise keep the basename and version matches.
        selected_ref = self._strip_default_registry(image_name)
        if selected_ref != selected_basename:
            exact = [m for m in matches if self._strip_default_registry(m[1]["docker_image"]) == selected_ref]
            matches = exact or matches

        if not matches:
            raise RuntimeError(f"Selected AIM catalog image '{image_name}' is not Ready or does not exist")

        aim, model = max(matches, key=lambda match: self._parse_version_key(match[1].get("version")))
        if len(matches) > 1:
            logger.info(f"Selected highest Ready version for '{selected_basename}': {model['docker_image']}")
        return {
            "aim": aim,
            "image_name": model["image_name"],
            "docker_image": model["docker_image"],
            "gpu_count": model["gpu_count"],
            "requires_hf_token": model["requires_hf_token"],
        }

    def _load_models_from_api(self, name_filter=None):
        """
        Discover AIM models from the cluster API.

        Calls GET {base_url}/v1/inference/models and filters to only Ready AIMs.
        Authenticates using kubectl OIDC token if available.

        Args:
            name_filter: Optional ordered list of model names. When provided, only
                        models whose model_name is in this list are returned,
                        sorted by their position in the list.
                        Unmatched names are logged as warnings.

        Returns:
            List of model dicts
        """
        logger.info("Discovering AIMs from cluster API")
        aims = self._fetch_ready_aim_records()
        self.ready_aim_count = len(aims)

        models = []
        for aim in aims:
            status_value = aim.get("status_value") or aim.get("status", {}).get("status", "")
            if status_value != "Ready":
                resource_name = aim.get("resource_name", aim.get("metadata", {}).get("name", "unknown"))
                logger.debug(f"Skipping AIM '{resource_name}' with status '{status_value}'")
                continue

            model = self._map_aim_to_model(aim)
            models.append(model)
            logger.debug(
                f"Discovered AIM: {model['model_name']} "
                f"(image={model['image_name']}, gpus={model['gpu_count']}, hf_token={model['requires_hf_token']})"
            )

        # Keep pre-dedup list for image-ref matching (which must pin exact versions)
        all_models = list(models)

        # Version filtering vs dedup:
        # - Specific version/range: skip dedup, return all models matching the filter
        # - "latest" or unset: deduplicate by image_name, keeping highest version
        version_filter = self._get_version_filter()

        if version_filter and version_filter != "latest":
            logger.info(f"Applying version filter: {version_filter} (skipping dedup)")
            models = self._apply_version_filter(models, version_filter)
        else:
            models = self._deduplicate_models(models)
            if not name_filter:
                # No profile for the cluster's GPUs makes the model impossible here, not a failure of ours:
                # leave it out, as the nightly health gate does for the same default selection.
                runnable = [m for m in models if not m["no_supported_profiles"]]
                if len(runnable) != len(models):
                    logger.info(f"Excluded {len(models) - len(runnable)} models with no supported profile")
                models = runnable

        # Apply name filter if provided, preserving config file order.
        # Entries can be HF model names (e.g. "deepseek-ai/DeepSeek-R1") or
        # docker image refs with a version tag (e.g. "ghcr.io/silogen/aim-foo:0.11.0").
        # Image refs are matched by image_name + version against the undeduped list,
        # so the exact pinned version is used regardless of what dedup would pick.
        self.filter_not_ready = []
        self.filter_version_excluded = []
        if name_filter:
            deduped_by_hf_name = {m["model_name"]: m for m in models}
            all_by_image_version = {(m["image_name"], m["version"]): m for m in all_models}
            all_by_docker_image = {self._strip_default_registry(m["docker_image"]): m for m in all_models}

            result = []
            seen_image_names = set()
            unmatched = []

            for entry in name_filter:
                if ":" in entry:
                    image_name, version = self._parse_image_ref(entry)
                    # An org-qualified ref pins the exact image: the same image_name:version can be
                    # published under several orgs and must not collapse onto one of them.
                    stripped = self._strip_default_registry(entry)
                    model = all_by_docker_image.get(stripped) or all_by_image_version.get((image_name, version))
                    if model and model["image_name"] not in seen_image_names:
                        result.append(model)
                        seen_image_names.add(model["image_name"])
                    elif model is None:
                        unmatched.append(entry)
                    else:
                        logger.warn(f"Filter entry skipped, its image name is already selected: {entry}")
                else:
                    model = deduped_by_hf_name.get(entry)
                    if model and model["image_name"] not in seen_image_names:
                        result.append(model)
                        seen_image_names.add(model["image_name"])
                    elif model is None:
                        unmatched.append(entry)

            for entry in sorted(unmatched):
                logger.warn(f"Filter entry not found in API results: {entry}")

            if not result:
                # Image-ref entries match against all_models directly, so when nothing survived
                # only bare HF model names can have been Ready before AIM_VERSION / dedup.
                ready_hf_names = {m["model_name"] for m in all_models}
                for entry in name_filter:
                    if ":" not in entry and entry in ready_hf_names:
                        self.filter_version_excluded.append(entry)
                    else:
                        self.filter_not_ready.append(entry)

            models = result
            logger.info(f"Name filter: kept {len(models)} models matching filter")

        logger.info(f"Discovered {len(models)} Ready AIMs from cluster API")
        return models

    def _filter_removed_all_message(self):
        """Explain why AIM_CATALOG_FILTER left nothing although the cluster has Ready AIMs."""
        parts = []
        if self.filter_not_ready:
            reasons = self._unavailable_reasons(self.filter_not_ready)
            detail = "; ".join(f"{e} ({reasons.get(e, 'no status reason available')})" for e in self.filter_not_ready)
            parts.append(f"smoke models not Ready on this cluster: {detail}")
        if self.filter_version_excluded:
            version_filter = self._get_version_filter()
            if version_filter and version_filter != "latest":
                parts.append(
                    f"Ready but removed by AIM_VERSION {version_filter}: {', '.join(self.filter_version_excluded)}"
                )
            else:
                parts.append(
                    f"Ready but superseded by default catalog deduplication: {', '.join(self.filter_version_excluded)}"
                )
        return (
            f"AIM_CATALOG_FILTER matched none of the {self.ready_aim_count} Ready AIMs from the cluster API. "
            + ". ".join(parts)
            + ". Failing the suite so a filter that removed every model is not reported as a false green."
        )

    def _unavailable_reasons(self, entries):
        """Best-effort map of filter entry to the status.conditions reason of its non-Ready AIM."""
        try:
            records = self._fetch_aim_records(None)
            mapped = [(aim, self._map_aim_to_model(aim)) for aim in records]
            reasons = {}
            for entry in entries:
                matches = self._match_unavailable_records(entry, mapped)
                if not matches:
                    continue
                if len(matches) == 1:
                    reasons[entry] = self._aim_failure_reason(matches[0][0])
                else:
                    ordered = sorted(matches, key=lambda pair: self._strip_default_registry(pair[1]["docker_image"]))
                    reasons[entry] = "; ".join(
                        f"{self._strip_default_registry(model['docker_image'])}: {self._aim_failure_reason(aim)}"
                        for aim, model in ordered
                    )
            return reasons
        except Exception as e:  # noqa: BLE001 -- the reason is a nicety; the suite fails either way
            logger.warn(f"Could not look up why filtered AIMs are not Ready: {e}")
            return {}

    @staticmethod
    def _aim_failure_reason(aim):
        """Extract failing condition reasons or status fallback from an AIM record."""
        conditions = aim.get("status", {}).get("conditions") or []
        failing = [c.get("reason") for c in conditions if c.get("status") == "False" and c.get("reason")]
        status_value = aim.get("status_value") or aim.get("status", {}).get("status")
        return ", ".join(failing) or status_value or "unknown status"

    def _match_unavailable_records(self, entry, mapped):
        """Find matching AIM records for a filter entry, preferring exact image-ref matches over basename+version."""
        if ":" in entry:
            stripped = self._strip_default_registry(entry)
            exact = [pair for pair in mapped if self._strip_default_registry(pair[1]["docker_image"]) == stripped]
            if exact:
                return exact
            target_ref = self._parse_image_ref(entry)
            return [pair for pair in mapped if (pair[1]["image_name"], pair[1]["version"]) == target_ref]
        return [pair for pair in mapped if pair[1]["model_name"] == entry]

    def _map_aim_to_model(self, aim):
        """
        Map a single AIM API response dict to the internal model format.

        The API response uses Pydantic's serialization with computed fields,
        so it may contain both top-level convenience fields and nested structures.

        Args:
            aim: Dict from the /v1/inference/models API response

        Returns:
            Dict with keys: model_name, image_name, docker_image, gpu_count, requires_hf_token
        """
        # Extract nested status.imageMetadata.model fields
        status = aim.get("status", {})
        image_metadata = status.get("imageMetadata", status.get("image_metadata", {}))
        model_meta = image_metadata.get("model", {})

        # model_name: prefer canonicalName, fall back to resource_name
        canonical_name = model_meta.get("canonicalName", model_meta.get("canonical_name"))
        resource_name = aim.get("resource_name", aim.get("metadata", {}).get("name", ""))
        model_name = canonical_name or resource_name

        # docker_image: full image reference
        docker_image = aim.get("image_reference", aim.get("spec", {}).get("image", ""))

        # image_name: short name extracted from docker image or resource_name
        image_name = self._extract_image_name(docker_image, resource_name)

        # gpu_count: from recommendedDeployments on AIMClusterModel.status. The
        # primary AIMClusterProfile could be a better source once exposed.
        recommended = model_meta.get("recommendedDeployments", model_meta.get("recommended_deployments", []))
        gpu_count = self._extract_gpu_count(recommended)

        # requires_hf_token
        hf_required = model_meta.get("hfTokenRequired", model_meta.get("hf_token_required"))
        requires_hf_token = bool(hf_required) if hf_required is not None else False

        version = self._extract_version(docker_image)

        return {
            "no_supported_profiles": has_no_supported_profiles(status.get("conditions")),
            "model_name": model_name,
            "image_name": image_name,
            "docker_image": docker_image,
            "gpu_count": gpu_count,
            "requires_hf_token": requires_hf_token,
            "version": version,
        }

    @staticmethod
    def _extract_image_name(docker_image, resource_name):
        """
        Extract a short image name from a full docker image reference.

        Strips registry prefix and version tag to produce names like "aim-foo".
        For example: "amdenterpriseai/aim-foo:0.8.4" -> "aim-foo"

        Falls back to resource_name if docker_image is empty or unparseable.

        Args:
            docker_image: Full docker image string (e.g., "registry/aim-name:tag")
            resource_name: Fallback resource name from k8s metadata

        Returns:
            Short image name string
        """
        if not docker_image:
            return resource_name or "unknown"

        # Strip registry/org prefix: "registry.io/org/aim-foo:tag" -> "aim-foo:tag"
        image_with_tag = docker_image.rsplit("/", 1)[-1]
        # Strip tag: "aim-foo:tag" -> "aim-foo"
        image_name = re.split(r"[:@]", image_with_tag)[0]

        return image_name or resource_name or "unknown"

    @staticmethod
    def _extract_gpu_count(recommended_deployments):
        """
        Extract GPU count from recommendedDeployments list.

        Tries common field names for GPU count across deployment entries
        and returns the minimum found value.

        Args:
            recommended_deployments: List of deployment config dicts from API

        Returns:
            Integer GPU count, defaults to 1 if not found
        """
        if not recommended_deployments:
            return 1

        gpu_counts = []
        gpu_field_names = ["gpuCount", "numGpus", "gpu_count", "num_gpus", "gpus"]

        for deployment in recommended_deployments:
            if not isinstance(deployment, dict):
                continue
            for field_name in gpu_field_names:
                if field_name in deployment:
                    try:
                        count = int(deployment[field_name])
                        if count > 0:
                            gpu_counts.append(count)
                            break
                    except (ValueError, TypeError):
                        continue

        return min(gpu_counts) if gpu_counts else 1

    @staticmethod
    def _extract_version(docker_image):
        """
        Extract version tag from a docker image reference.

        For example: "amdenterpriseai/aim-foo:0.8.5" -> "0.8.5"
        Returns None if no tag is present or image is empty.
        """
        if not docker_image:
            return None

        # Digest references (image@sha256:...) don't have version tags
        if "@" in docker_image:
            return None

        if ":" in docker_image:
            tag = docker_image.rsplit(":", 1)[-1]
            # Ignore registry port numbers (e.g., registry:5000/org/image)
            if tag and not tag.startswith("sha256") and "/" not in tag:
                return tag
        return None

    @staticmethod
    def _parse_version_key(version_string):
        """
        Parse a version string into a comparable key.

        Uses packaging.version.Version for proper semver comparison,
        so "0.8.5-preview" < "0.8.5" and "0.9.0" > "0.8.5".
        Returns a tuple of (Version, original_string) for deterministic ordering
        when Version parsing fails.
        """
        if not version_string:
            return (Version("0"), "")
        try:
            return (Version(version_string), version_string)
        except InvalidVersion:
            return (Version("0"), version_string)

    def _get_version_filter(self):
        """
        Resolve the AIM_VERSION filter from Robot Framework variables or environment.

        Returns:
            Version filter string (e.g., "0.8.5", ">=0.9.0", "latest") or None
        """
        try:
            from robot.libraries.BuiltIn import BuiltIn  # noqa: PLC0415

            value = BuiltIn().get_variable_value("${AIM_VERSION}")
            if value and value not in ["None", "${None}", ""]:
                return str(value)
        except Exception:
            pass

        value = os.environ.get("AIM_VERSION")
        if value:
            return value

        return None

    def _deduplicate_models(self, models):
        """
        Deduplicate models by image_name, keeping the highest version.

        Multiple versions of the same model may exist (e.g., 0.8.4 and 0.8.5).
        When two models share the same image_name, the one with the higher
        semver version wins. If versions are equal or unparseable, the first
        occurrence is kept.

        Args:
            models: List of model dicts with at least 'image_name' and 'version' keys

        Returns:
            Deduplicated list of model dicts
        """
        seen = {}
        for model in models:
            key = model["image_name"]
            if key in seen:
                existing_ver = self._parse_version_key(seen[key].get("version"))
                new_ver = self._parse_version_key(model.get("version"))
                if new_ver > existing_ver:
                    logger.debug(f"Replacing {key} version {seen[key].get('version')} with {model.get('version')}")
                    seen[key] = model
            else:
                seen[key] = model
        if len(seen) < len(models):
            logger.info(f"Deduplicated {len(models)} AIMs to {len(seen)} unique image names (kept highest versions)")
        return list(seen.values())

    def _apply_version_filter(self, models, version_filter):
        """
        Filter models by a version constraint.

        Supported formats:
            - "0.8.5"    — exact match
            - ">=0.8.5"  — minimum version (inclusive)
            - ">0.8.5"   — greater than
            - "<=0.8.5"  — maximum version (inclusive)
            - "<0.8.5"   — less than
            - "latest"   — keep only the latest version per image_name (default dedup)

        Args:
            models: List of model dicts (must have "version" key)
            version_filter: Version constraint string

        Returns:
            Filtered list of model dicts
        """
        if not version_filter or version_filter == "latest":
            return models

        # Parse operator and version
        match = re.match(r"^(>=|>|<=|<)?\s*(.+)$", version_filter)
        if not match:
            logger.warn(f"Invalid version filter '{version_filter}', returning all models")
            return models

        operator = match.group(1) or "=="
        target_str = match.group(2).strip()

        try:
            target = Version(target_str)
        except InvalidVersion:
            logger.warn(f"Cannot parse version '{target_str}' for filtering, returning all models")
            return models

        filtered = []
        for model in models:
            model_version_str = model.get("version")
            if not model_version_str:
                logger.debug(f"Skipping {model['image_name']}: no version tag")
                continue

            try:
                model_version = Version(model_version_str)
            except InvalidVersion:
                logger.debug(f"Skipping {model['image_name']}: unparseable version '{model_version_str}'")
                continue

            if operator == "==" and model_version == target:
                filtered.append(model)
            elif operator == ">=" and model_version >= target:
                filtered.append(model)
            elif operator == ">" and model_version > target:
                filtered.append(model)
            elif operator == "<=" and model_version <= target:
                filtered.append(model)
            elif operator == "<" and model_version < target:
                filtered.append(model)

        logger.info(f"Version filter '{version_filter}': {len(models)} models -> {len(filtered)} models")
        return filtered

    @staticmethod
    def _remove_tests_with_tag(suite, tag):
        """Remove every suite test carrying the given control tag."""
        for test in list(suite.tests):
            if tag in [str(test_tag) for test_tag in test.tags]:
                suite.tests.remove(test)

    def _apply_tag_filters(self, suite):
        """Apply INCLUDE_TAGS and EXCLUDE_TAGS variables to the suite."""
        include_tags = self._get_variable(suite, "INCLUDE_TAGS")
        exclude_tags = self._get_variable(suite, "EXCLUDE_TAGS")

        def is_valid_tag_filter(tag_value):
            return tag_value and tag_value not in [None, "None", "${None}", ""]

        has_include = is_valid_tag_filter(include_tags)
        has_exclude = is_valid_tag_filter(exclude_tags)
        if not has_include and not has_exclude:
            logger.debug("No tag filtering applied (INCLUDE_TAGS and EXCLUDE_TAGS not set)")
            return

        tests_before = len(suite.tests)
        if has_include:
            logger.info(f"Applying INCLUDE_TAGS filter: {include_tags}")
            suite.filter(included_tags=include_tags)
        if has_exclude:
            logger.info(f"Applying EXCLUDE_TAGS filter: {exclude_tags}")
            suite.filter(excluded_tags=exclude_tags)
        logger.info(f"Tag filtering: {tests_before} tests -> {len(suite.tests)} tests")

    def start_suite(self, data, result):
        """
        Listener method called when suite starts (Listener API v3).
        Dynamically creates test cases for all models.

        This method generates all test cases first, then applies tag filtering
        based on INCLUDE_TAGS and EXCLUDE_TAGS Robot Framework variables.

        IMPORTANT: This listener only activates for aim_catalog.robot suite.
        When used with other suites, it safely does nothing.

        Args:
            data: Suite data (robot.running.model.TestSuite)
            result: Suite result (robot.result.model.TestSuite)
        """
        self.current_suite = data

        # Only generate tests for the aim_catalog suite itself.
        # This allows arguments.txt to be safely used for all test runs.
        # Matched exactly rather than by substring: a substring test also claims sibling suites
        # whose names merely start with the same words (aim_catalog_cleanup.robot), which would
        # inject the whole generated model-deploy catalog into a suite that only regression-tests
        # the cleanup keywords.
        suite_name = data.name.lower() if data.name else ""
        is_aim_catalog = suite_name in ("aim_catalog", "aim catalog")

        logger.debug(f"AimCatalogGenerator.start_suite called for: '{data.name}' (parent: {data.parent is not None})")

        if not is_aim_catalog:
            logger.debug(f"Skipping test generation for suite '{data.name}' (not aim_catalog)")
            return

        # There are two ways to opt out of the catalog, and they work at different times:
        #
        #   --exclude aim-catalog        RF prunes the suite at build time, because every
        #                                static test in it — placeholder included — carries
        #                                that tag. This listener is never called at all.
        #   --variable EXCLUDE_TAGS:...  The suite did get built, so it lands here.
        #
        # Short-circuit before the cluster API discovery below, so an opted-out run neither
        # generates model-deploy tests nor emits the discovery guard's failing test on
        # clusters that hold no Ready AIMs. Clearing the suite leaves it genuinely empty
        # rather than reporting passing static tests for a catalog that was never exercised.
        # Robot does not report that as a skipped suite: run as part of a directory, the
        # cleared suite contributes nothing at all while the run stays green off its
        # siblings; run as the sole datasource, Robot exits 252 ("suite contains no tests").
        # The workflow's executed-test assertion is what keeps the first case from passing
        # as a green lane that ran nothing.
        #
        # The `aim-catalog` tag stamped on each *generated* test (see `common_tags`) plays no
        # part in either path. Generated tests are created here, in start_suite, after RF has
        # already applied CLI tag filters, so their tags can never suppress anything from the
        # command line; their only consumer is the `_apply_tag_filters` call further down.
        # Keep both the static tests' tags and this short-circuit: neither covers for the other.
        exclude_tags = self._get_variable(data, "EXCLUDE_TAGS")
        if exclude_tags and exclude_tags not in ("None", "${None}") and "aim-catalog" in exclude_tags:
            data.tests.clear()
            logger.info(f"EXCLUDE_TAGS='{exclude_tags}' excludes aim-catalog — skipping AIM catalog generation")
            return

        selected_image = self._get_variable(data, "AIM_CATALOG_MODEL")
        selected_image = selected_image if selected_image not in (None, "", "None", "${None}") else None
        if selected_image:
            # The authored BDD scenario is the executable specification for the
            # workflow's one-model path. Resolve it now so the scenario carries the
            # same model-derived tags as generated tests before variable filtering.
            #
            # Guarded for the same reason the full-catalog discovery below is: a selector
            # naming an image that is absent or not Ready raises out of start_suite, which
            # Listener v3 downgrades to a listener error. The placeholder is still in the
            # suite at this point and would remain its passing test, so the selected-model
            # job would exit 0 having deployed nothing.
            try:
                selected = self.resolve_ready_aim(selected_image)
            except Exception as e:
                self._fail_discovery(data, f"AIM catalog discovery failed: {e}")
                return
            try:
                from robot.libraries.BuiltIn import BuiltIn  # noqa: PLC0415

                builtin = BuiltIn()
                builtin.set_suite_variable("${SELECTED_AIM_RECORD}", selected["aim"])
                builtin.set_suite_variable("${SELECTED_AIM_IMAGE}", selected["docker_image"])
                builtin.set_suite_variable("${SELECTED_AIM_HF}", selected["requires_hf_token"])
                builtin.set_suite_variable("${MAX_GPU_COUNT}", selected["gpu_count"])
            except Exception:
                logger.warn("Could not publish selected AIM suite variables")

            self._remove_tests_with_tag(data, "DYNAMIC_TEST_PLACEHOLDER")
            for test in data.tests:
                if "SELECTED_AIM_LIFECYCLE" not in [str(tag) for tag in test.tags]:
                    continue
                test.tags.add(f"model:{selected['image_name']}")
                test.tags.add(f"gpus:{selected['gpu_count']}")
                test.tags.add(f"requires-gpu-count:{selected['gpu_count']}")
                test.tags.add(f"requires-gpu-unallocated:{selected['gpu_count']}")
                version = self._extract_version(selected["docker_image"])
                if version:
                    test.tags.add(f"version:{version}")
                if selected["requires_hf_token"]:
                    test.tags.add("requires-hf-token")
            self._apply_tag_filters(data)
            logger.info(f"Running the authored lifecycle scenario for selected AIM: {selected_image}")
            return

        # The authored lifecycle is opt-in. Full-catalog runs keep their established
        # generated per-model tests and must not execute an unconfigured selector test.
        self._remove_tests_with_tag(data, "SELECTED_AIM_LIFECYCLE")

        # Resolve the optional AIM_CATALOG_FILTER override and discover models.
        # This lets arguments.txt carry a safe default listener while callers switch
        # sources via --variable instead of --listener.
        #
        # Both the filter load (a missing .txt raises FileNotFoundError; one that names no
        # models at all raises ValueError) and the API discovery can fail. A raise here is
        # only logged as a Listener v3 error — the passing placeholder test would remain the
        # suite's sole test and the job would exit 0 (false green). Wrap both so any failure
        # becomes a real failing test.
        test_mode_var = self._get_variable(data, "TEST_MODE")
        if test_mode_var:
            self.test_mode = test_mode_var

        logger.info("Discovering AIMs from cluster API...")
        try:
            catalog_source = self._get_variable(data, "AIM_CATALOG_FILTER")
            if catalog_source:
                logger.info(f"AIM_CATALOG_FILTER variable overrides constructor: {catalog_source}")
                if catalog_source.lower() not in ("api", "none"):
                    self.name_filter = self._load_model_names(catalog_source)
                    logger.info(f"Loaded {len(self.name_filter)} model names from {catalog_source}")
                else:
                    self.name_filter = None

            self.models = self._load_models_from_api(name_filter=self.name_filter)
        except Exception as e:
            self._fail_discovery(data, f"AIM catalog discovery failed: {e}")
            return

        if not self.models and self.name_filter and self.ready_aim_count:
            self._fail_discovery(data, self._filter_removed_all_message())
            return

        if not self.models:
            self._fail_discovery(
                data,
                "AIM catalog discovery returned 0 Ready AIMs from the cluster API. "
                "The catalog suite has nothing to test — failing the suite so an "
                "empty or failed discovery is not reported as a false green.",
            )
            return

        logger.info(f"Generating test cases for {len(self.models)} AIM models")

        # Compute max GPU count across discovered models so the project quota
        # can be set once to cover the largest model being tested.
        # Quota is a minimum guarantee — other workloads get preempted.
        # A failure here must fail the suite like discovery does: an exception out of a Listener v3
        # start_suite is only logged, and the placeholder test would then pass (false green).
        try:
            import HardwareRequirements  # noqa: PLC0415 -- on Robot's pythonpath, not the library's own

            # Only models the cluster can host count: the hardware filter drops the rest, and a quota
            # sized for a model that will not run would starve the ones that do.
            max_gpu_count = max(
                (
                    m["gpu_count"]
                    for m in self.models
                    if HardwareRequirements.can_run(
                        [f"requires-gpu-count:{m['gpu_count']}", f"requires-gpu-unallocated:{m['gpu_count']}"]
                    )
                ),
                default=1,
            )
        except (Exception, SystemExit) as e:  # the hardware check stops a run with SystemExit by design
            self._fail_discovery(data, f"AIM catalog hardware check failed: {e}")
            return
        logger.info(f"Max GPU count across catalog: {max_gpu_count}")

        # Set as suite variable for use in deploy template
        try:
            from robot.libraries.BuiltIn import BuiltIn  # noqa: PLC0415

            BuiltIn().set_suite_variable("${MAX_GPU_COUNT}", max_gpu_count)
        except Exception:
            logger.warn("Could not set MAX_GPU_COUNT suite variable")

        # Generate all test cases
        self._generate_test_cases(data)
        logger.info(f"Generated {len(data.tests)} test cases")

        self._remove_tests_with_tag(data, "DYNAMIC_TEST_PLACEHOLDER")

        self._apply_tag_filters(data)

    def _fail_discovery(self, data, message):
        """Replace the suite's tests with a single failing guard test.

        A raised exception in a Listener v3 ``start_suite`` is only logged as a
        listener error; the static placeholder test still runs and passes, so an
        empty or failed discovery would exit 0 (false green). Emitting a real
        failing test makes Robot mark the suite failed and the run exit non-zero.
        """
        logger.warn(message)
        for test in list(data.tests):
            data.tests.remove(test)
        guard = data.tests.create(
            name=AIM_CATALOG_DISCOVERY_TEST_NAME,
            tags=["aim-catalog", "discovery"],
        )
        guard.doc = "Fails when the AIM catalog cannot be discovered for this run."
        escaped = re.sub(r"([$%@&])\{", r"\\\1{", message.replace("\\", "\\\\"))
        guard.body.create_keyword(name="Fail", args=[escaped])

    def log_message(self, message):
        """Listener v3 hook: redact credentials from a log message before it is
        written to output.xml / log.html.

        RequestsLibrary logs full request and session headers — including the
        Authorization bearer token — at INFO. Mutating the message here scrubs the
        token from the persisted artifacts. This applies to the whole run, not just
        the aim_catalog suite, since the listener is registered globally.
        """
        try:
            message.message = redact_sensitive(message.message)
        except AttributeError:
            pass

    # Framework-level messages flow through `message`; redact those too.
    message = log_message

    def _get_variable(self, suite_data, var_name):
        """
        Get a variable value from Robot Framework's variable scopes.

        Tries BuiltIn library first (resolves command-line --variable overrides),
        then falls back to reading from the suite model's Variables section.

        The BuiltIn approach is needed because command-line --variable values are
        applied at the variable scope level during execution, not in the parsed
        suite model. Without BuiltIn, the listener always sees the file-level
        default (e.g., ${None}) instead of the CLI override.

        Args:
            suite_data: Suite data object
            var_name: Variable name (without ${} wrapper)

        Returns:
            Variable value or None if not found
        """
        # Try BuiltIn first — this resolves command-line --variable overrides
        try:
            from robot.libraries.BuiltIn import BuiltIn  # noqa: PLC0415

            value = BuiltIn().get_variable_value(f"${{{var_name}}}")
            if value is not None:
                return str(value)
        except Exception as e:
            logger.debug(f"BuiltIn not available for variable {var_name}: {e}")

        # Fall back to suite model variables (from *** Variables *** section)
        try:
            if hasattr(suite_data, "resource") and hasattr(suite_data.resource, "variables"):
                for var in suite_data.resource.variables:
                    if var.name == f"${{{var_name}}}":
                        return var.value[0] if var.value else None
        except (AttributeError, IndexError, TypeError) as e:
            logger.debug(f"Could not access variable {var_name} from suite.resource.variables: {e}")

        return None

    def _generate_test_cases(self, suite):
        """
        Generate all test cases for all models.

        For each model, creates a sequence of test cases based on test_mode:
        - Deploy test
        - Running state verification test
        - Inference test (full/smoke mode)
        - Metrics test (full mode)
        - Undeploy test
        """
        # Every model's tests share one suite, and Robot results reject two tests with the same name there. Names stay
        # as short as uniqueness allows, so a model whose display name is unique keeps its usual test names: two images
        # sharing a display name also name the image, several versions of one image (a version range) the version, and
        # the same image and version published under different orgs the full image reference.
        # The deploy test deploys a model by its image reference alone, so two records with one reference are the same
        # model: test it once rather than twice under two names that the report could not tell apart.
        unique: dict[str, dict] = {}
        for model in self.models:
            ref = self._strip_default_registry(model["docker_image"])
            if ref in unique:
                logger.warn(
                    f"AIM catalog records {unique[ref]['model_name']!r} and {model['model_name']!r} share the image {ref}; "
                    "testing it once"
                )
                continue
            unique[ref] = model
        self.models = list(unique.values())
        names = [m["model_name"] for m in self.models]
        images = [(m["model_name"], m["image_name"]) for m in self.models]
        versions = [(m["model_name"], m["image_name"], m.get("version")) for m in self.models]
        # Results identify a model by its image and version; models that share both, whatever their display names,
        # are told apart there only by an image:<reference> tag, which leaves their test names untouched.
        image_versions = [(m["image_name"], m.get("version")) for m in self.models]
        for model in self.models:
            model_name = model["model_name"]
            image_name = model["image_name"]
            test_model = model_name
            image_ref = ""
            shared_image = images.count((model_name, image_name)) > 1
            # A model with no version tag (a digest reference, kept when the version filter cannot be parsed) has only its
            # full reference to tell it apart from another copy of its image.
            if versions.count((model_name, image_name, model.get("version"))) > 1 or (
                shared_image and not model.get("version")
            ):
                image_ref = self._strip_default_registry(model["docker_image"])
                test_model = f"{model_name} ({image_ref})"
            elif shared_image:
                test_model = f"{model_name} ({image_name}:{model['version']})"
            elif names.count(model_name) > 1:
                test_model = f"{model_name} ({image_name})"
            if image_versions.count((image_name, model.get("version"))) > 1:
                image_ref = self._strip_default_registry(model["docker_image"])
            model = {**model, "test_model": test_model}
            gpu_count = model["gpu_count"]
            requires_hf_token = model["requires_hf_token"]

            logger.info(f"Generating tests for {model_name}")

            version = model.get("version")

            # Common tags for all tests of this model
            common_tags = [
                f"model:{image_name}",
                f"gpus:{gpu_count}",
                # Hardware premise, so the HardwareRequirements listener (registered after this
                # one) drops the model's tests on a cluster whose nodes are too small for it.
                f"requires-gpu-count:{gpu_count}",
                # The suite creates a project whose quota the API refuses without this many unallocated GPUs.
                f"requires-gpu-unallocated:{gpu_count}",
                "aim-catalog",
            ]

            if version:
                common_tags.append(f"version:{version}")

            if image_ref:
                # Tells apart, in results, the same image and version published under different orgs.
                common_tags.append(f"image:{image_ref}")

            if requires_hf_token:
                common_tags.append("requires-hf-token")

            # 1. Deploy test
            self._create_deploy_test(suite, model, common_tags)

            # 2. Running state verification test
            self._create_running_state_test(suite, model, common_tags)

            # 3. Inference test (skip in 'quick' mode)
            if self.test_mode in ["full", "smoke"]:
                self._create_inference_test(suite, model, common_tags)

            # 4. Metrics test (only in 'full' mode)
            if self.test_mode == "full":
                self._create_metrics_test(suite, model, common_tags)

            # 5. Undeploy test
            self._create_undeploy_test(suite, model, common_tags)

    def _generated_test_name(self, template, model_name):
        return template.format(model=model_name)

    def _create_deploy_test(self, suite, model, common_tags):
        """Create deployment test case for a model."""
        model_name = model["model_name"]
        image_name = model["image_name"]

        tc = suite.tests.create(
            name=self._generated_test_name(AIM_CATALOG_TEST_NAMES_BY_ROLE["deploy"], model["test_model"]),
            tags=common_tags + ["deploy", "deployment"],
            timeout=self.TEST_TIMEOUT,
        )

        # Set documentation
        tc.doc = f"Deploy AIM model {model_name} and verify workload is created"

        # Call test template from resource file
        tc.body.create_keyword(
            name="Test Template: Deploy AIM Model",
            args=[model["docker_image"], model["requires_hf_token"]],
        )

    def _create_running_state_test(self, suite, model, common_tags):
        """Create running state verification test case for a model."""
        model_name = model["model_name"]
        image_name = model["image_name"]

        tc = suite.tests.create(
            name=self._generated_test_name(AIM_CATALOG_TEST_NAMES_BY_ROLE["running_state"], model["test_model"]),
            tags=common_tags + ["deploy", "status"],
            timeout=self.TEST_TIMEOUT,
        )

        tc.doc = f"Verify that deployed {model_name} reaches Running status"

        tc.body.create_keyword(
            name="Test Template: Verify AIM Running State",
            args=[model["docker_image"]],
        )

    def _create_inference_test(self, suite, model, common_tags):
        """Create inference test case for a model."""
        model_name = model["model_name"]
        image_name = model["image_name"]

        tc = suite.tests.create(
            name=self._generated_test_name(AIM_CATALOG_TEST_NAMES_BY_ROLE["inference"], model["test_model"]),
            tags=common_tags + ["inference", "external"],
            timeout=self.TEST_TIMEOUT,
        )

        tc.doc = f"Test inference capability of {model_name} via external endpoint"

        tc.body.create_keyword(
            name="Test Template: Run AIM Inference",
            args=[model["docker_image"]],
        )

    def _create_metrics_test(self, suite, model, common_tags):
        """Create metrics verification test case for a model."""
        model_name = model["model_name"]
        image_name = model["image_name"]

        tc = suite.tests.create(
            name=self._generated_test_name(AIM_CATALOG_TEST_NAMES_BY_ROLE["metrics"], model["test_model"]),
            tags=common_tags + ["metrics", "analytics"],
            timeout=self.TEST_TIMEOUT,
        )

        tc.doc = f"Verify that inference metrics are available for {model_name}"

        tc.body.create_keyword(
            name="Test Template: Verify AIM Metrics",
            args=[model["docker_image"]],
        )

    def _create_undeploy_test(self, suite, model, common_tags):
        """Create undeployment test case for a model."""
        model_name = model["model_name"]
        image_name = model["image_name"]

        tc = suite.tests.create(
            name=self._generated_test_name(AIM_CATALOG_TEST_NAMES_BY_ROLE["undeploy"], model["test_model"]),
            tags=common_tags + ["undeploy", "cleanup"],
            timeout=self.TEST_TIMEOUT,
        )

        tc.doc = f"Undeploy {model_name} and verify cleanup"

        tc.body.create_keyword(
            name="Test Template: Undeploy AIM Model",
            args=[model["docker_image"]],
        )

    # Library keywords (utility methods that can be called from Robot tests)

    def get_loaded_models(self):
        """
        Get list of loaded model names.

        Returns:
            List of model names that were loaded from configuration
        """
        return [model["model_name"] for model in self.models]

    def get_model_count(self):
        """
        Get total number of models loaded.

        Returns:
            Integer count of models
        """
        return len(self.models)

    def get_model_info(self, image_name):
        """
        Get information about a specific model by image name.

        Args:
            image_name: The image_name of the model to look up

        Returns:
            Dictionary with model information or None if not found
        """
        for model in self.models:
            if model["image_name"] == image_name:
                return model
        return None
