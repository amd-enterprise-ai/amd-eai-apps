# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Frontend E2E tests for AIRM UI using Browser Library (Playwright).
...                 Tests verify UI behavior for cluster management, the admin dashboard,
...                 RBAC, storage management, secrets management, and other AIRM UI
...                 features.

Resource            resources/common/suite_setup.resource
# Resolved through this suite's --pythonpath entry for apps/api/airm/specs (arguments.txt).
# These UI scenarios adopt shared projects too — "a ready project with user access exists"
# is an AIRM keyword, and the tracking list it appends to lives in that resource, not here.
Resource            resources/airm_projects.resource

Suite Setup         Validate UI test prerequisites
# Declared here AND installed on the execution root by AdoptedProjectCleanupModifier (see
# arguments.txt). Neither alone covers every entrypoint: this is only reached when this
# directory is the root, and the modifier only loads when the run consumes arguments.txt.
# The modifier is a no-op when the root already declares this teardown.
Suite Teardown      Clean Up Adopted Projects
