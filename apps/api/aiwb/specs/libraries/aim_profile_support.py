# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Cluster-side profile support for AIM models, shared by the catalog selection and the nightly health gate."""

from __future__ import annotations

from typing import Any


def has_no_supported_profiles(conditions: Any) -> bool:
    """True when the controller reports ManagedProfilesReady=False with reason NoSupportedProfiles.

    Such a model has no profile for the cluster's GPUs, so it can never run there.
    """
    return any(
        isinstance(c, dict)
        and c.get("type") == "ManagedProfilesReady"
        and c.get("status") == "False"
        and c.get("reason") == "NoSupportedProfiles"
        for c in conditions or []
    )
