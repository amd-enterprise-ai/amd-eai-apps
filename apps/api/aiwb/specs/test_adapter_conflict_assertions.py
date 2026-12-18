# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for the deployment version helpers used by the adapter-change scenarios."""

import pytest
from AdapterConflictAssertions import deployment_generation, stale_edit_refusal_should_report_a_newer_generation

REFUSAL = {
    "detail": "The deployment was changed by someone else after it was read.",
    "additionalInfo": {"currentGeneration": 5},
}


def test_generation_is_read_from_the_deployment_metadata():
    assert deployment_generation({"metadata": {"name": "svc", "generation": 3}}) == 3


@pytest.mark.parametrize("deployment", [{}, {"metadata": {}}, {"metadata": {"generation": None}}])
def test_a_deployment_without_a_generation_fails(deployment):
    with pytest.raises(AssertionError, match="generation as an integer"):
        deployment_generation(deployment)


@pytest.mark.parametrize("generation", ["3", 3.0, True, False])
def test_a_generation_that_is_not_an_integer_fails(generation):
    """A boolean is an int to Python but is never a version, so it is refused with the other non-integers."""
    with pytest.raises(AssertionError, match="generation as an integer"):
        deployment_generation({"metadata": {"generation": generation}})


def test_a_refusal_reporting_a_newer_generation_passes():
    stale_edit_refusal_should_report_a_newer_generation(REFUSAL, 4)


def test_a_refusal_that_does_not_blame_someone_else_fails():
    with pytest.raises(AssertionError, match="changed by someone else"):
        stale_edit_refusal_should_report_a_newer_generation({**REFUSAL, "detail": "Conflict"}, 4)


@pytest.mark.parametrize("viewed", [5, 6])
def test_a_refusal_reporting_no_newer_generation_fails(viewed):
    with pytest.raises(AssertionError, match="newer version"):
        stale_edit_refusal_should_report_a_newer_generation(REFUSAL, viewed)


def test_a_refusal_without_a_generation_fails():
    with pytest.raises(AssertionError, match="newer version"):
        stale_edit_refusal_should_report_a_newer_generation({"detail": REFUSAL["detail"]}, 4)
