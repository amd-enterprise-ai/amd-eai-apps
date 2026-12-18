# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

_MULTIMODAL_TAGS = {"vision", "vision-language", "image-to-text", "image-text-to-text", "multimodal"}


class ChatAimSelector:
    """Keyword library for selecting AIM models by capability."""

    @staticmethod
    def find_multimodal_aim(aims_list, profiles=None):
        """Return the first Ready, non-HF-gated multimodal AIM, or None.

        With ``profiles``, only AIMs that have a Ready, automatically selectable profile with a
        matching node, a profile name and a non-zero accelerator count qualify (the same
        predicate the deploy-time profile resolver uses, so a selected AIM is always pinnable): a catalog entry can be Ready yet
        undeployable on this hardware.
        """
        deployable = None
        if profiles is not None:
            deployable = set()
            for p in profiles:
                spec = p.get("spec", {})
                status = p.get("status", {})
                if (
                    status.get("status") == "Ready"
                    and (status.get("matchingNodes") or 0) >= 1
                    and not spec.get("manualSelectionOnly")
                    and spec.get("aimId")
                    and spec.get("acceleratorCount")
                    and p.get("metadata", {}).get("name")
                ):
                    deployable.add(spec["aimId"])
        for aim in aims_list:
            status = aim.get("status", {})
            if status.get("status") != "Ready":
                continue
            if deployable is not None and status.get("aimId") not in deployable:
                continue
            model_meta = status.get("imageMetadata", {}).get("model", {})
            if model_meta.get("hfTokenRequired"):
                continue
            tags = set(model_meta.get("tags") or [])
            if tags & _MULTIMODAL_TAGS:
                return aim
        return None
