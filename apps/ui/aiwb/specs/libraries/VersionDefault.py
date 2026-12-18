# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import re

from robot.libraries.BuiltIn import BuiltIn

_OFFICIAL = re.compile(r"^v?\d+\.\d+\.\d+(\+[0-9A-Za-z.-]+)?$")


class VersionDefault:
    """Keyword library deriving which AIM version the deploy wizard should default to."""

    @staticmethod
    def expected_default_version(options, latest_label):
        """Return the option text the wizard should preselect, given the offered options.

        Options are listed newest first. The newest Ready official release is preferred;
        otherwise the newest Ready version; otherwise the first option. Only the preferred
        official release carries ``latest_label``.
        """
        parsed = [(o, o.split()[0], "Unsupported" not in o) for o in options]
        for text, version, ready in parsed:
            if ready and _OFFICIAL.match(version):
                return text
        for text, _, ready in parsed:
            if ready:
                return text
        return parsed[0][0]

    @staticmethod
    def has_ready_official_release(options):
        return any(
            "Unsupported" not in o and _OFFICIAL.match(o.split()[0]) for o in options
        )

    @classmethod
    def verify_default_version(cls, selected, options, latest_label):
        """Assert the wizard preselected the expected version and labelled it only if official."""
        expected = cls.expected_default_version(options, latest_label)
        if selected != expected:
            raise AssertionError(f"Default version {selected!r} != expected {expected!r}")
        # The wizard renders the badge as a separate " (Latest)" marker; version metadata
        # such as "1.2.3+Latest" must not count as it.
        labelled = f"({latest_label})" in selected
        official = cls.has_ready_official_release(options)
        if labelled != official:
            raise AssertionError(
                f"Default version {selected!r} "
                f"{'lacks' if official else 'wrongly carries'} the {latest_label!r} label"
            )

    @staticmethod
    def get_open_select_option_texts(option_selector):
        """Return the text of every option of the open select listbox, in order."""
        run = BuiltIn().run_keyword
        return [run("Get Text", option) for option in run("Get Elements", option_selector)]
