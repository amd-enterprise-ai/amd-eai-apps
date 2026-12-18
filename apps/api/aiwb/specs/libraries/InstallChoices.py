# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Robot Framework library that reads the choices an installation made at install time."""

import json
import os
import subprocess

_KUBECTL_TIMEOUT = 60
_API_CONTAINER = "aiwb"
_KEY_MANAGEMENT_ENV_VAR = "API_KEYS_MANAGEMENT_ENABLED"
_ROUTING_ENV_VAR = "AIM_ROUTING_ENABLED"
_BLUEPRINTS_ENV_VAR = "BLUEPRINTS_EXPERIMENTAL_ENABLED"
_RUNTIME_CONFIG_ENV_VAR = "AIM_CLUSTER_RUNTIME_CONFIG_NAME"
_DEFAULT_RUNTIME_CONFIG_NAME = "default"
# The kubectl context the run's pre-run filter reads the install from (HardwareRequirements).
_CONTEXT_ENV_VAR = "E2E_CLUSTER_CONTEXT"


def routing_enabled(runtime_config: dict) -> bool:
    """Whether a cluster runtime config publishes models and workspaces outside the cluster.

    Routing is on unless the config says otherwise, which is what an install that never
    set the choice gets.
    """
    return runtime_config.get("spec", {}).get("routing", {}).get("enabled", True)


def api_flag_enabled(name: str, env_value: str | None, default: bool = True) -> bool:
    """Whether one of the API's install-time switches, as the deployment carries it, is on.

    Read exactly as the API reads it: absent takes the switch's default, which is on for a chart that
    predates a switch that can be turned off and off for an experimental one, and any value other than
    "true" or "false" is refused, because the API refuses to start on it. An install in that state is
    broken, not one that made the choice a scenario needs.
    """
    value = str(default).lower() if env_value is None else env_value.strip().lower()
    if value not in ("true", "false"):
        raise ValueError(f"{name} must be 'true' or 'false', got {env_value!r}")
    return value == "true"


def _kubectl(*args: str, context: str | None = None) -> str:
    # An omitted context is the one the pre-run filter judged the install by, so both read one cluster.
    context = context or os.environ.get(_CONTEXT_ENV_VAR) or None
    cmd = ["kubectl", *args]
    if context:
        cmd += ["--context", context]
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=_KUBECTL_TIMEOUT,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("kubectl not found on PATH, cannot read the install's choices") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"kubectl {' '.join(args)} timed out after {_KUBECTL_TIMEOUT}s") from exc
    if result.returncode != 0:
        raise RuntimeError(f"kubectl {' '.join(args)} failed: {result.stderr}")
    return result.stdout


def _api_envs(namespace: str, deployment: str, context: str | None = None) -> dict[str, str]:
    """The environment the installation gave the API container."""
    output = _kubectl("get", "deployment", deployment, "-n", namespace, "-o", "json", context=context)
    for container in json.loads(output)["spec"]["template"]["spec"]["containers"]:
        if container["name"] == _API_CONTAINER:
            return {env["name"]: env.get("value", "") for env in container.get("env", [])}
    return {}


class InstallChoices:
    ROBOT_LIBRARY_SCOPE = "GLOBAL"

    def external_publishing_enabled(self, namespace: str, deployment: str, context: str | None = None) -> bool:
        """Whether the installation has the Workbench publish models and workspaces outside the cluster.

        Either side publishing is enough: the API publishes workspaces and reports external
        addresses by its own flag, and the cluster AIM runtime config it deploys against publishes
        models. The config is read by the name the API uses, so an install that renamed it is
        still read correctly.
        """
        env = _api_envs(namespace, deployment, context)
        if api_flag_enabled(_ROUTING_ENV_VAR, env.get(_ROUTING_ENV_VAR)):
            return True
        runtime_config = env.get(_RUNTIME_CONFIG_ENV_VAR) or _DEFAULT_RUNTIME_CONFIG_NAME
        output = _kubectl("get", "aimclusterruntimeconfig", runtime_config, "-o", "json", context=context)
        return routing_enabled(json.loads(output))

    def api_key_management_enabled(self, namespace: str, deployment: str, context: str | None = None) -> bool:
        """Whether the installation offers API key management.

        Reads the flag the installation gave the API deployment, so a regression that serves the
        endpoints anyway fails the scenario instead of letting it skip.
        """
        env = _api_envs(namespace, deployment, context)
        return api_flag_enabled(_KEY_MANAGEMENT_ENV_VAR, env.get(_KEY_MANAGEMENT_ENV_VAR))

    def blueprints_enabled(self, namespace: str, deployment: str, context: str | None = None) -> bool:
        """Whether the installation turned the experimental blueprint endpoints on.

        Experimental, so an installation that never set the switch has them off.
        """
        env = _api_envs(namespace, deployment, context)
        return api_flag_enabled(_BLUEPRINTS_ENV_VAR, env.get(_BLUEPRINTS_ENV_VAR), default=False)
