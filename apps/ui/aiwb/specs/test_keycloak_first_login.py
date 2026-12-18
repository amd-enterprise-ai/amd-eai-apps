# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).parent / "libraries"))
import KeycloakFirstLogin as module  # noqa: E402
import pytest  # noqa: E402
from KeycloakFirstLogin import KeycloakFirstLogin  # noqa: E402


class Keycloak:
    """Pages in the order a user passes through them; the app shows once the forms are done.

    Keycloak's v2 theme renders every page, forms included, inside a main element, so main is visible throughout.
    """

    def __init__(self, *forms):
        self.forms = list(forms)
        self.filled = {}
        self.submits = 0

    def current(self):
        return self.forms[0] if self.forms else "app"

    def __call__(self, name, *args):
        if name == "Run Keyword And Return Status":
            selector = args[1]
            page = self.current()
            return {
                module.APP: True,
                module.NEW_PASSWORD: page == "password",
                module.FIRST_NAME: page == "profile",
                module.LAST_NAME: page == "profile",
            }.get(selector, False)
        if name == "Get Element Count":
            return 0 if self.current() == "app" else 1
        if name == "Fill Text":
            self.filled[args[0]] = args[1]
        if name == "Click":
            self.submits += 1
            self.forms.pop(0)
        return None


@pytest.fixture
def drive(monkeypatch):
    def start(page):
        clock = iter(x * 0.5 for x in range(10**6))
        monkeypatch.setattr(module, "BuiltIn", lambda: MagicMock(run_keyword=page))
        monkeypatch.setattr(module.time, "monotonic", lambda: next(clock))
        return page

    return start


def test_a_user_with_nothing_to_complete_is_left_alone(drive):
    page = drive(Keycloak())

    KeycloakFirstLogin.complete_keycloak_required_actions("secret")

    assert page.submits == 0
    assert page.filled == {}


def test_a_forced_password_change_is_answered_with_a_different_password(drive):
    page = drive(Keycloak("password"))

    KeycloakFirstLogin.complete_keycloak_required_actions("secret")

    assert page.filled[module.NEW_PASSWORD] == page.filled[module.CONFIRM_PASSWORD] != "secret"
    assert page.submits == 1


def test_a_profile_form_after_the_password_change_is_completed_too(drive):
    page = drive(Keycloak("password", "profile"))

    KeycloakFirstLogin.complete_keycloak_required_actions("secret")

    assert page.submits == 2
    assert page.filled[module.FIRST_NAME] and page.filled[module.LAST_NAME]


def test_a_user_who_never_reaches_the_app_fails_at_the_deadline(drive):
    drive(Keycloak("stuck"))

    with pytest.raises(AssertionError, match="did not load"):
        KeycloakFirstLogin.complete_keycloak_required_actions("secret", timeout="5s")


def test_a_robot_time_string_is_accepted(drive):
    drive(Keycloak())

    KeycloakFirstLogin.complete_keycloak_required_actions("secret", "30s")
