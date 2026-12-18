# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Library    ../libraries/ClusterEnvironmentCheck.py


*** Keywords ***
The gateway problem should be reported
    The gateway-auth check should be warn
