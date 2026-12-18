# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       End-to-end coverage for the catalog diffusion flow: deploy a published
...                 text-to-video AIM from the catalog and confirm it is
...                 discoverable as a diffusion capability, and only as that.
...
...                 Requires a diffusion-tagged AIM image in the cluster catalog. Where none is
...                 published the scenario skips, so a cluster without one reports skipped
...                 rather than failing.
Resource            resources/aiwb_diffusion.resource
Resource            resources/aiwb_aims.resource
Resource            resources/airm_keywords.resource
Resource            resources/airm_projects.resource
Suite Teardown      Run Keywords    AIM deployments created by this suite are removed
...                 AND    Clean Up All Tracked Resources
...                 AND    Release quota held by shared projects
Test Tags           aims    diffusion    requires-gpu    needs-aim-images    requires-gpu-unallocated:1


*** Test Cases ***
Catalog diffusion deployment is discoverable only as a diffusion capability
    [Documentation]    A deployed catalog diffusion AIM is listed when deployments are filtered to
    ...    diffusion, and is not offered as a chat or transcription model.
    Given a ready project with user access exists
    And a diffusion-capable AIM exists in the catalog
    And the project has GPU quota available
    And the diffusion AIM is deployed and running
    When the project's deployments are listed by capability
    Then the running deployment should be listed as diffusion-capable
    And the running deployment should not be offered as a chat model
    And the running deployment should not be offered as a transcription model
