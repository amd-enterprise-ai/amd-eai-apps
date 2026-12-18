# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Retries a test's setup step when the gateway dropped the request on a closed aiwb-api connection.

The gateway can reuse an upstream connection the API has just closed as idle, and then answers 503
"connection termination" without the request having been handled. That says nothing about the
behaviour under test, so a setup step that hits it is run again. Only setup is wrapped: the step
under test must still fail on it, and every other failure fails the setup at once.
"""

from __future__ import annotations

import re
import time

from robot.api import logger
from robot.api.deco import keyword, library
from robot.errors import ExecutionFailed
from robot.libraries.BuiltIn import BuiltIn

# TODO: remove once the cluster runs an AIWB chart in which the gateway closes idle upstream
# connections before the API does; that is the real fix.
CONNECTION_TERMINATION = re.compile(r"reset reason: connection termination \(expected \d+, got 503\)")
ATTEMPTS = 3
WAIT_SECONDS = 6.0


@library(scope="GLOBAL", auto_keywords=False)
class SetupRetry:
    def __init__(self, attempts: int = ATTEMPTS, wait_seconds: float = WAIT_SECONDS) -> None:
        self._attempts = int(attempts)
        self._wait_seconds = float(wait_seconds)

    @keyword("Run Setup Retrying Gateway Connection Termination")
    def run_setup(self, name: str, *args: object) -> object:
        """Runs setup keyword ``name``, again after a pause when it fails only on the gateway's 503 connection termination."""
        for attempt in range(1, self._attempts + 1):
            try:
                return BuiltIn().run_keyword(name, *args)
            except ExecutionFailed as error:
                if error.dont_continue or error.skip or attempt == self._attempts:
                    raise
                if not CONNECTION_TERMINATION.search(str(error)):
                    raise
                logger.warn(
                    f"'{name}' hit a gateway 503 connection termination "
                    f"(attempt {attempt}/{self._attempts}), retrying in {self._wait_seconds:g}s: {error}"
                )
                time.sleep(self._wait_seconds)
        raise AssertionError("unreachable: the last attempt either returns or raises")
