#!/usr/bin/env bash
set -euo pipefail

# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT
# Run both layers without a cluster or registry: Python regression tests stub run(), while the
# Robot suite drives the shipped CLI through a fixture-backed kubectl executable.
# This suite sits outside the skill folder on purpose: the catalog vendors everything in a
# skill folder, and these tests are only ever run from this repository.
test_dir=$(cd "$(dirname "$0")" && pwd)
python3 "${test_dir}/test_environment_check.py" "$@"
python3 "${test_dir}/test_preflight_fix.py"
(
  cd "${test_dir}/specs" || exit
  uv run --locked robot --argumentfile arguments.txt environment_check.robot preflight_fix.robot
)
