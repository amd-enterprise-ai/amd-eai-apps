# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Robot Framework library for reading and judging deployment versions in adapter-change scenarios."""

from robot.api.deco import keyword


@keyword("Deployment Generation")
def deployment_generation(deployment: dict) -> int:
    """The ``metadata.generation`` a deployment response reports, which names the version it was read at."""
    generation = deployment.get("metadata", {}).get("generation")
    if not isinstance(generation, int) or isinstance(generation, bool):
        raise AssertionError(
            f"Deployment should report its generation as an integer, got: {deployment.get('metadata')}"
        )
    return generation


@keyword("Stale Edit Refusal Should Report A Newer Generation")
def stale_edit_refusal_should_report_a_newer_generation(refusal: dict, viewed_generation: int) -> None:
    """Assert the refusal blames a change by someone else and reports a version newer than the one viewed.

    ``refusal`` is the error body of the refused save; ``viewed_generation`` is the generation the
    saved change was based on. Reporting the newer version is what lets the user reload and decide again.
    """
    detail = refusal.get("detail", "")
    if "changed by someone else" not in detail:
        raise AssertionError(f"Refusal should explain the deployment was changed by someone else, got: {refusal}")
    current = (refusal.get("additionalInfo") or {}).get("currentGeneration")
    if not isinstance(current, int) or isinstance(current, bool) or current <= viewed_generation:
        raise AssertionError(
            f"Refusal should report a newer version than the {viewed_generation} the user opened, got: {refusal}"
        )
