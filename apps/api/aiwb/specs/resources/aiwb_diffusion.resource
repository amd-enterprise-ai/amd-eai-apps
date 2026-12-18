# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       High-level keywords for the AIWB catalog diffusion flow: selecting a
...                 diffusion-capable (text-to-video) AIM from the catalog and
...                 discovering the running deployment through the inference capability surface.

Resource            aiwb_aims.resource
Resource            aiwb_common.resource
Library             Collections
Library             Diffusion
Library             SpeechToText


*** Keywords ***
# Given-step keywords

A diffusion-capable AIM exists in the catalog
    [Documentation]    Selects a Ready AIM whose catalog tags mark it diffusion capable
    ...    (diffusion / text-to-video) via Select AIM, which populates the full
    ...    model state the deploy chain reads. Models also tagged chat or transcription are passed
    ...    over, because the scenario asserts the deployment is offered as no other capability.
    ...    Must run before the GPU-quota step so that step sizes quota for this model, not the
    ...    catalog's smallest. Skips when no such model is published, so a cluster without a
    ...    diffusion AIM image reports skipped rather than failing.
    ...    Sets: TEST_AIM_NAME, TEST_AIM (and derived display/canonical).
    ${aims}=    All Ready AIMs
    ${name}=    First Diffusion Capable Aim Name    ${aims}
    Skip If    $name is None
    ...    No diffusion-only AIM is published in this cluster's catalog — publish a diffusion-tagged AIM image that is not also tagged chat or transcription to run this test.
    Select AIM    ${name}

The diffusion AIM is deployed and running
    [Documentation]    Deploys the already-selected diffusion AIM (see "A diffusion-capable AIM
    ...    exists in the catalog") and waits for Running. Run after the GPU-quota step so the deploy
    ...    uses this model's profile.
    ...    Sets: TEST_AIM_ID
    AIM is deployed and running

# When-step keywords

The project's deployments are listed by capability
    [Documentation]    Lists the project's inference deployments filtered to each capability, so
    ...    the diffusion deployment can be checked against all of them. Reads every page, so a
    ...    deployment on a later page of a busy shared project cannot pass a "not offered" check by
    ...    accident.
    ...    Sets: TEST_DIFFUSION_DEPLOYMENT_IDS, TEST_CHAT_DEPLOYMENT_IDS, TEST_TRANSCRIPTION_DEPLOYMENT_IDS
    ${namespace}=    Get Project Namespace
    ${diffusion_ids}=    Ids Of Deployments With Capability    ${namespace}    diffusion
    ${chat_ids}=    Ids Of Deployments With Capability    ${namespace}    chat
    ${transcription_ids}=    Ids Of Deployments With Capability    ${namespace}    transcription
    VAR    ${TEST_DIFFUSION_DEPLOYMENT_IDS}    ${diffusion_ids}    scope=TEST
    VAR    ${TEST_CHAT_DEPLOYMENT_IDS}    ${chat_ids}    scope=TEST
    VAR    ${TEST_TRANSCRIPTION_DEPLOYMENT_IDS}    ${transcription_ids}    scope=TEST

# Then-step keywords

The running deployment should be listed as diffusion-capable
    [Documentation]    Requires: TEST_AIM_ID, TEST_DIFFUSION_DEPLOYMENT_IDS
    List Should Contain Value    ${TEST_DIFFUSION_DEPLOYMENT_IDS}    ${TEST_AIM_ID}
    ...    msg=Running diffusion deployment ${TEST_AIM_ID} should be listed as diffusion-capable

The running deployment should not be offered as a chat model
    [Documentation]    Requires: TEST_AIM_ID, TEST_CHAT_DEPLOYMENT_IDS
    List Should Not Contain Value    ${TEST_CHAT_DEPLOYMENT_IDS}    ${TEST_AIM_ID}
    ...    msg=Diffusion deployment ${TEST_AIM_ID} should not be offered as a chat model

The running deployment should not be offered as a transcription model
    [Documentation]    Requires: TEST_AIM_ID, TEST_TRANSCRIPTION_DEPLOYMENT_IDS
    List Should Not Contain Value    ${TEST_TRANSCRIPTION_DEPLOYMENT_IDS}    ${TEST_AIM_ID}
    ...    msg=Diffusion deployment ${TEST_AIM_ID} should not be offered as a transcription model
