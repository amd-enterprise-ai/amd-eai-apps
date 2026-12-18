# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import time

from robot.libraries.BuiltIn import BuiltIn
from robot.utils import timestr_to_secs

APP = "css=main"
# Every page of Keycloak's v2 login theme, forms included, is a main element with this title.
KEYCLOAK_PAGE = "css=#kc-page-title"
NEW_PASSWORD = "css=#password-new"
CONFIRM_PASSWORD = "css=#password-confirm"
FIRST_NAME = "css=#firstName"
LAST_NAME = "css=#lastName"
SUBMIT = 'css=form input[type="submit"], form button[type="submit"] >> nth=0'


class KeycloakFirstLogin:
    """Completes the forms Keycloak shows a user on a first login, until the app loads."""

    @staticmethod
    def complete_keycloak_required_actions(current_password, timeout="60s"):
        """Wait for the app, answering any forced password or profile form on the way.

        A user created with a temporary password must change it before Keycloak hands
        back to the app, so the app's main area never shows until those forms are done.
        """
        run = BuiltIn().run_keyword

        def shown(selector):
            return run("Run Keyword And Return Status", "Wait For Elements State", selector, "visible", "timeout=1s")

        limit = timestr_to_secs(timeout)
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            if shown(APP) and run("Get Element Count", KEYCLOAK_PAGE) == 0:
                return
            if shown(NEW_PASSWORD):
                replacement = f"{current_password}-changed"
                run("Fill Text", NEW_PASSWORD, replacement)
                run("Fill Text", CONFIRM_PASSWORD, replacement)
                run("Click", SUBMIT)
            elif shown(FIRST_NAME):
                run("Fill Text", FIRST_NAME, "Temporary")
                if shown(LAST_NAME):
                    run("Fill Text", LAST_NAME, "User")
                run("Click", SUBMIT)
        raise AssertionError(f"the app did not load within {limit:g}s of logging in")
