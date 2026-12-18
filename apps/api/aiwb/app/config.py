# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import os
import re


def _env_flag(name: str, default: bool = True) -> bool:
    """Read an install-time switch; an unset variable takes `default`.

    Unrecognised values fail startup rather than falling back to the default: these switches add
    or remove an access path, so a typo must not silently decide which.
    """
    value = os.getenv(name, str(default)).strip().lower()
    if value not in ("true", "false"):
        raise ValueError(f"{name} must be 'true' or 'false', got {value!r}")
    return value == "true"


LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
CLUSTER_HOST = os.getenv("CLUSTER_HOST", "http://localhost:8080")
# Host interactive workspaces are served on (e.g. https://workspaces.<domain>).
# Kept separate from CLUSTER_HOST (the workloads/inference host) so workspaces get
# their own gateway virtual host and stay clear of the inference routes' exact-match
# vhost and cluster-auth gate on workloads.<domain>.
WORKSPACES_HOST = os.getenv("WORKSPACES_HOST", "http://localhost:8080")
API_SERVICE_PORT = int(os.getenv("API_SERVICE_PORT", 8002))

# Install-time choice (Helm `aim.routing.enabled`). Off, nothing AIWB deploys is published through
# the gateway: models and workspaces are reachable only at their in-cluster address, and routing
# is left to the operator's own solution. Covers workspaces as well as models.
AIM_ROUTING_ENABLED = _env_flag("AIM_ROUTING_ENABLED")

# Install-time choice (Helm `apiKeysManagement.enabled`). Off, the API serves no API-key
# endpoints and never connects to OpenBao, for installs that bring their own access control.
API_KEYS_MANAGEMENT_ENABLED = _env_flag("API_KEYS_MANAGEMENT_ENABLED")

# Install-time choice (Helm `blueprintsExperimental.enabled`). Experimental, so off unless asked
# for. Off, the API serves no blueprint catalog or blueprint deployment endpoints.
BLUEPRINTS_EXPERIMENTAL_ENABLED = _env_flag("BLUEPRINTS_EXPERIMENTAL_ENABLED", default=False)
# Parent domain of the per-deployment hosts blueprints are served on (bp-<deployment id>.<domain>,
# where <deployment id> is the full UUID), without scheme. Kept apart from WORKSPACES_HOST so
# overriding the workspaces host does not move them.
BLUEPRINTS_DOMAIN = os.getenv("BLUEPRINTS_DOMAIN", "").strip()
_DNS_LABEL = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
# 253, the Kubernetes hostname limit, minus len("bp-<36-character UUID>.").
_MAX_BLUEPRINTS_DOMAIN_LENGTH = 253 - len("bp-.") - 36
if BLUEPRINTS_EXPERIMENTAL_ENABLED:
    if not BLUEPRINTS_DOMAIN:
        # Every deployment needs a host, so an install that turned blueprints on without a domain
        # cannot serve any of them. Failing at startup shows that when the install is made, not on
        # the first user's deploy.
        raise ValueError("BLUEPRINTS_DOMAIN must be set when BLUEPRINTS_EXPERIMENTAL_ENABLED is 'true'")
    # The value is placed after `bp-<id>.` in every route's hostname, so a scheme, port or path
    # would produce hosts the gateway rejects or serves under the wrong name.
    if not re.fullmatch(rf"{_DNS_LABEL}(\.{_DNS_LABEL})*", BLUEPRINTS_DOMAIN):
        raise ValueError(
            "BLUEPRINTS_DOMAIN must be a bare DNS name of lowercase letters, digits and hyphens, "
            f"without scheme, port, path or trailing slash, got '{BLUEPRINTS_DOMAIN}'"
        )
    # Kubernetes limits a hostname to 253 characters, and every route's host prepends the
    # deployment's label to the domain.
    if len(BLUEPRINTS_DOMAIN) > _MAX_BLUEPRINTS_DOMAIN_LENGTH:
        raise ValueError(
            f"BLUEPRINTS_DOMAIN must be at most {_MAX_BLUEPRINTS_DOMAIN_LENGTH} characters, leaving room for the "
            f"'bp-<deployment id>.' prefix of each blueprint host, got {len(BLUEPRINTS_DOMAIN)}"
        )

# Standalone mode: restrict access to default namespace only.
# Combined mode (false): allow access to user's project namespaces.
STANDALONE_MODE = os.getenv("STANDALONE_MODE", "true").lower() == "true"

# Metadata prefixes for labels and annotations on Kubernetes resources
EAI_APPS_METADATA_PREFIX = os.getenv(
    "EAI_APPS_METADATA_PREFIX", "airm.silogen.ai"
)  # TODO: Will change to "apps.eai.amd.com" in the future
AIWB_METADATA_PREFIX = os.getenv("AIWB_METADATA_PREFIX", "aiwb.apps.eai.amd.com")

# Shared annotation key for tracking who submitted a resource
SUBMITTER_ANNOTATION = f"{EAI_APPS_METADATA_PREFIX}/submitter"

# AI Gateway Prometheus metric names — configurable so deployments using a
# different AI gateway or OTel collector can point at their own metric names.
AI_GW_TOKEN_USAGE_METRIC = os.getenv("AI_GW_TOKEN_USAGE_METRIC", "gen_ai_client_token_usage_sum")
AI_GW_REQUEST_DURATION_METRIC = os.getenv(
    "AI_GW_REQUEST_DURATION_METRIC", "gen_ai_server_request_duration_seconds_count"
)
