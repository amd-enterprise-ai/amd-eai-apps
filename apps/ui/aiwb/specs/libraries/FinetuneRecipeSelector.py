# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Robot Framework library for picking fine-tuning recipes by serving capability."""

# The capability a serving profile declares when its runtime can load a LoRA adapter.
# A profile that omits it can serve the base weights but can never mount an adapter,
# so an adapter trained against that base model has nowhere to be deployed.
_ADAPTER_FEATURE = "adapters"

# Only a Ready profile describes a configuration the cluster can actually serve today.
_READY = "Ready"


def _adapter_capable_aim_ids(cluster_profiles):
    """Collect the aimIds this cluster can actually mount an adapter onto.

    Both halves of the test matter: a Pending or Degraded profile describes serving the
    cluster cannot currently do, and a Ready profile without the feature describes a
    runtime that will refuse the adapter. Ids are casefolded so a catalog that differs
    only in the casing of a Hugging Face repository id still joins.
    """
    aim_ids = set()
    for profile in cluster_profiles or []:
        spec = profile.get("spec", {})
        status = profile.get("status", {})
        if status.get("status") != _READY:
            continue
        if _ADAPTER_FEATURE not in (spec.get("features") or []):
            continue
        aim_id = spec.get("aimId")
        if aim_id:
            aim_ids.add(aim_id.casefold())
    return aim_ids


def _published_aim_ids(cluster_profiles):
    """Collect the aimIds this cluster publishes any profile for, whatever it says.

    Status and features are deliberately not filtered here: this set answers "has the
    catalog said anything at all about this base model", which is a different question
    from whether what it said permits an adapter. Ids are casefolded to join the same
    way as elsewhere.
    """
    aim_ids = set()
    for profile in cluster_profiles or []:
        aim_id = profile.get("spec", {}).get("aimId")
        if aim_id:
            aim_ids.add(aim_id.casefold())
    return aim_ids


def _first_non_gated_lora_recipe(finetunable_models, cluster_profiles, want_adapter_support):
    """Return the canonicalName of the first LoRA recipe on the wanted side of the split.

    Gated recipes are excluded either way. The wizard disables its Next button on the model
    step until a gated model has a Hugging Face token selected, so a gated pick could never
    reach the training-settings step where the output options are shown.

    The negative side requires a published profile as well as the absence of an
    adapter-capable one. The wizard reads an empty profile listing as unknown rather than
    as a refusal and leaves the option offered, so a base model the catalog is silent about
    provokes none of the behaviour the negative scenario exists to observe: it would wait
    on an option that never becomes unavailable. Only a published "no" withdraws it, and
    only such a base model is a valid pick.
    """
    capable_aim_ids = _adapter_capable_aim_ids(cluster_profiles)
    published_aim_ids = _published_aim_ids(cluster_profiles)
    for model in finetunable_models or []:
        if model.get("trainingType") != "lora":
            continue
        if model.get("hfTokenRequired") is not False:
            continue
        canonical_name = model.get("canonicalName")
        if not canonical_name:
            continue
        aim_id = canonical_name.casefold()
        if want_adapter_support:
            if aim_id in capable_aim_ids:
                return canonical_name
        elif aim_id in published_aim_ids and aim_id not in capable_aim_ids:
            return canonical_name
    return ""


class FinetuneRecipeSelector:
    """Keyword library for selecting fine-tuning recipes by serving capability."""

    @staticmethod
    def lora_offer_check_keyword(offered):
        """Return the name of the wizard check matching whether LoRA output should be offered."""
        if offered:
            return "LoRA fine-tuning should stay on offer"
        return "LoRA fine-tuning should be withheld and explained"

    @staticmethod
    def find_lora_recipe_and_expected_adapter_offer(finetunable_models, cluster_profiles):
        """Return a non-gated LoRA recipe and whether the wizard should offer LoRA output.

        Prefers a base model whose published profiles withhold adapter serving, because that
        is the case where the wizard has to act; on a cluster where every such base model can
        serve adapters it falls back to one that can, where LoRA must stay on offer. Either
        way the wizard's behaviour is checked against what this cluster's catalog publishes,
        so the scenario never needs to skip.

        Returns:
            A two-item list ``[canonicalName, offered]``, or ``["", False]`` when the cluster
            has no non-gated LoRA recipe at all.
        """
        without = _first_non_gated_lora_recipe(
            finetunable_models, cluster_profiles, want_adapter_support=False
        )
        if without:
            return [without, False]
        with_support = _first_non_gated_lora_recipe(
            finetunable_models, cluster_profiles, want_adapter_support=True
        )
        if with_support:
            return [with_support, True]
        # A base model the catalog is silent about keeps the option offered.
        for model in finetunable_models or []:
            if model.get("trainingType") == "lora" and model.get("hfTokenRequired") is False:
                if model.get("canonicalName"):
                    return [model["canonicalName"], True]
        return ["", False]

    @staticmethod
    def find_lora_recipe_with_adapter_support(finetunable_models, cluster_profiles):
        """Return the canonicalName of a LoRA recipe whose base model can serve adapters.

        The only safe pick for a scenario that goes on to choose LoRA output: taking the
        alphabetically first LoRA recipe instead would silently land on a base model whose
        adapters cannot be served, where the wizard now withholds the option and the
        scenario would wait for a radio that never becomes selectable.

        Takes the finetunable-models listing and the CLUSTER-scoped profiles listing,
        joined on ``canonicalName`` == ``spec.aimId``. Namespace-scoped profiles must not be
        passed in: they publish an empty ``spec.features``, so every base model would look
        adapter-incapable.

        Returns:
            The canonicalName of the first matching recipe, or "" when no LoRA-capable base
            model on this cluster can serve adapters — letting the caller skip rather than
            fail, since there is then nothing here to exercise.
        """
        return _first_non_gated_lora_recipe(
            finetunable_models,
            cluster_profiles,
            want_adapter_support=True,
        )
