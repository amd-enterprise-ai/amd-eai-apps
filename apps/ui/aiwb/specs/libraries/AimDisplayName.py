# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT


class AimDisplayName:
    """Keyword library for the names the UI shows for a catalog AIM."""

    @staticmethod
    def canonical_name_or_fallback(aim, fallback):
        """Return the AIM's catalog canonical name, or ``fallback`` when it publishes none.

        The UI lists a deployment by this name rather than by its resource name.
        """
        model = ((aim.get("status") or {}).get("imageMetadata") or {}).get("model") or {}
        return model.get("canonicalName") or fallback
