# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Picks the cluster a run tests against, never by list position.

AIRM lists every cluster it knows, including simulated ones that tests create (named
``<prefix>quota-race-<suffix>``). Taking the first entry therefore measures whichever cluster
happens to sort first, and a leaked simulated cluster silently becomes the cluster under test.
"""

from robot.api.deco import keyword

SIMULATED_MARKER = "-quota-race-"


@keyword
def simulated_cluster_name(prefix: str, suffix: str) -> str:
    """Name for a test-owned simulated cluster; the selector recognizes it by SIMULATED_MARKER."""
    return f"{prefix}{SIMULATED_MARKER.strip('-')}-{suffix}"


def _describe(clusters: list) -> str:
    return ", ".join(f"{c.get('name') or '<unnamed>'} ({c['id']})" for c in clusters) or "none"


@keyword
def select_cluster_under_test(clusters: list, cluster_name: str = "", cluster_id: str = "") -> dict:
    """Returns the cluster to test: the named/identified one, else the only non-simulated cluster.

    Fails loudly when the choice is not unambiguous rather than guessing.
    """
    if cluster_id:
        matches = [c for c in clusters if c["id"] == cluster_id]
    elif cluster_name:
        matches = [c for c in clusters if c.get("name") == cluster_name]
    else:
        matches = [c for c in clusters if c.get("name") and SIMULATED_MARKER not in c["name"]]
    wanted = cluster_id or cluster_name or "the only non-simulated cluster"
    if len(matches) != 1:
        raise AssertionError(
            f"Cannot pick the cluster under test ({wanted}): {len(matches)} match. "
            f"Set CLUSTER_NAME or CLUSTER_ID. Clusters listed: {_describe(clusters)}"
        )
    return matches[0]
