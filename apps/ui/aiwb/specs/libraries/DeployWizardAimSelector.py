# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import re
from collections import defaultdict

# The catalog groups model versions into one card by the repository their image came from.
SOURCE_REPOSITORY_ANNOTATION = "aim.eai.amd.com/source-repository"
SOURCE_TAG_ANNOTATION = "aim.eai.amd.com/source-tag"
# The label aim-engine stamps on a profile naming the model version that published it.
SOURCE_MODEL_LABEL = "aim.eai.amd.com/source-model"
MODEL_NAME_LABEL = "aiwb.apps.eai.amd.com/model-name"
# A release without a prerelease suffix, which is what the catalog card takes its details from.
OFFICIAL_RELEASE = re.compile(r"^v?\d+\.\d+\.\d+(\+[0-9A-Za-z.-]+)?$")
SEMVER = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def _title(aim):
    image_metadata = aim.get("status", {}).get("imageMetadata") or {}
    model = image_metadata.get("model") or {}
    oci = image_metadata.get("oci") or {}
    labels = aim["metadata"].get("labels") or {}
    return model.get("title") or oci.get("title") or labels.get(MODEL_NAME_LABEL) or aim["metadata"]["name"]


def _image_version(aim):
    oci = (aim.get("status", {}).get("imageMetadata") or {}).get("oci") or {}
    annotations = aim["metadata"].get("annotations") or {}
    return oci.get("version") or annotations.get(SOURCE_TAG_ANNOTATION) or ""


def _version_key(aim):
    match = SEMVER.search(_image_version(aim))
    return tuple(int(part) for part in match.groups()) if match else (0, 0, 0)


def _is_ready(aim):
    return aim.get("status", {}).get("status") == "Ready"


def _is_openly_deployable(aim):
    model = (aim.get("status", {}).get("imageMetadata") or {}).get("model") or {}
    return _is_ready(aim) and not model.get("hfTokenRequired")


def _card_title(family):
    """Returns the catalog card's title: that of the family's latest Ready official release.

    Without such a release the catalog falls back to its highest version whether Ready or not,
    which a listing of Ready models cannot see, so None is returned instead.
    """
    releases = [aim for aim in family if _is_ready(aim) and OFFICIAL_RELEASE.match(_image_version(aim).strip())]
    return _title(max(releases, key=_version_key)) if releases else None


def _ready_profile_sources(profiles):
    """Returns the model versions with a Ready profile, and the aimIds with an unlabelled one."""
    labelled, unlabelled = set(), set()
    for profile in profiles:
        if profile.get("status", {}).get("status") != "Ready":
            continue
        source_model = (profile.get("metadata", {}).get("labels") or {}).get(SOURCE_MODEL_LABEL)
        if source_model:
            labelled.add(source_model)
        else:
            unlabelled.add(profile.get("spec", {}).get("aimId"))
    return labelled, unlabelled


class DeployWizardAimSelector:
    """Keyword library for selecting AIM models to exercise the deploy wizard against."""

    @staticmethod
    def find_aim_versions_with_their_own_profiles(aims_list, profiles):
        """Return two versions of one catalog model and the title of its catalog card, or None.

        The result is a dict with the versions' resource names under ``versions`` and the card's
        title under ``card_title``. The card shows the model's latest Ready release, which need
        not be either version or share their titles. Both versions are Ready, need no HuggingFace
        token and each own a Ready profile labelled with their name, so the deploy wizard offers
        each one and can tell their profiles apart. A model with a Ready profile that names no
        version is skipped: the wizard keeps such a profile for every version, so the versions
        would not differ in what they serve. The choice is deterministic for a given catalog.
        """
        labelled, unlabelled = _ready_profile_sources(profiles)
        families = defaultdict(list)
        for aim in aims_list:
            repository = (aim["metadata"].get("annotations") or {}).get(SOURCE_REPOSITORY_ANNOTATION)
            if repository:
                families[repository].append(aim)
        for repository in sorted(families):
            card_title = _card_title(families[repository])
            if card_title is None:
                continue
            versions = sorted(
                aim["metadata"]["name"]
                for aim in families[repository]
                if _is_openly_deployable(aim)
                and aim["metadata"]["name"] in labelled
                and aim.get("status", {}).get("aimId") not in unlabelled
            )
            if len(versions) >= 2:
                return {"versions": versions[:2], "card_title": card_title}
        return None
