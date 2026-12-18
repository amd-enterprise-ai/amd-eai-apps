# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Static wiring checks for the project GPU allocation E2E scenario.

These pin the TEXT of the Robot files and nothing else: they build no response,
supply no metric values and call no production code. A green run here says the
scenario is still wired to the cluster-capacity keyword; it does not say the
ceiling is computed correctly.

That behaviour is asserted by the Robot scenario, which a pull request does not
execute by default: the AIWB API workflow only dry-runs the suite, and the real
suite runs on a push to main or an explicit dispatch. A maintainer can still
dispatch the real suite against a PR branch through the comment-triggered handler,
so this is the usual case rather than a guarantee. Ordinarily, then, this file is
the only thing here that executes on a PR, and these names are deliberately narrow
to keep a green check from being read as more than it is.
"""

from pathlib import Path

SPECS_DIR = Path(__file__).resolve().parent
PROJECTS_SUITE = SPECS_DIR / "projects.robot"
PROJECTS_RESOURCE = SPECS_DIR / "resources" / "aiwb_projects.resource"
CLUSTER_API_RESOURCE = SPECS_DIR / "resources" / "api" / "cluster.resource"


def _block(text: str, name: str) -> str:
    lines = text.splitlines()
    start = next((index for index, line in enumerate(lines) if line.rstrip() == name), None)
    assert start is not None, f"{name!r} not found"
    body = []
    for line in lines[start + 1 :]:
        if line and not line[0].isspace():
            break
        body.append(line)
    return "\n".join(body)


def test_no_quota_scenario_wires_to_the_cluster_capacity_keyword() -> None:
    """The no-quota scenario still routes through the cluster-capacity keyword."""
    suite = PROJECTS_SUITE.read_text()
    scenario = _block(suite, "Project without an assigned GPU quota sees cluster capacity available")

    assert "Given a fresh project with user access exists" in scenario
    assert 'When AIWB project workload metric request is sent for "gpu_device_utilization"' in scenario
    assert "And GPU device metric should report cluster capacity as its available ceiling" in scenario

    resource = PROJECTS_RESOURCE.read_text()
    keyword = _block(resource, "GPU device metric should report cluster capacity as its available ceiling")

    assert "Get AIWB Cluster Resources    expected_status=200" in keyword
    assert "${response.json()}[data][availableResources]    gpuCount" in keyword
    # The ceiling must be read from the AIWB endpoint under test, not from AIRM's
    # "Get cluster GPU capacity". Sourcing it from AIRM would assert AIWB's metric
    # against a different service's view of the cluster, so a disagreement between
    # the two would surface here as an unrelated-looking failure.
    assert "Get cluster GPU capacity" not in keyword
    assert 'GPU device metric should report an allocation ceiling of "${expected_gpu_count}"' in keyword
    assert "Should Be Empty" not in keyword

    api_resource = CLUSTER_API_RESOURCE.read_text()
    endpoint = _block(api_resource, "Cluster resources endpoint")
    request = _block(api_resource, "Get AIWB Cluster Resources")

    assert "Service API Endpoint    aiwb    endpoint=resources" in endpoint
    assert "Safe Get Request    ${endpoint}" in request


def test_delegated_ceiling_keyword_still_guards_against_an_empty_series() -> None:
    """The keyword the new one delegates to still refuses to pass vacuously."""
    resource = PROJECTS_RESOURCE.read_text()
    keyword = _block(resource, 'GPU device metric should report an allocation ceiling of "${expected_gpu_count}"')

    assert "Should Not Be Empty    ${allocation_series}" in keyword
    assert "Should Not Be Empty    ${values}" in keyword
    assert "FOR    ${datapoint}    IN    @{values}" in keyword
    assert "Should Be Equal As Numbers    ${value}    ${expected_gpu_count}" in keyword
