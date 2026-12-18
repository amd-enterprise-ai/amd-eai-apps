# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "libraries"))
import pytest  # noqa: E402
import VersionDefault as module  # noqa: E402
from unittest.mock import MagicMock  # noqa: E402
from VersionDefault import VersionDefault  # noqa: E402

LATEST = "Latest"


def test_official_release_is_default_and_labelled():
    options = ["1.3.0-rc1", "1.2.0 (Latest)", "1.1.0"]
    VersionDefault.verify_default_version("1.2.0 (Latest)", options, LATEST)


def test_prerelease_only_catalog_defaults_to_newest_unlabelled():
    VersionDefault.verify_default_version("1.3.0-rc1", ["1.3.0-rc1", "1.2.0-rc1"], LATEST)


def test_unsupported_release_is_skipped():
    options = ["1.3.0 (Unsupported)", "1.2.0 (Latest)"]
    VersionDefault.verify_default_version("1.2.0 (Latest)", options, LATEST)


def test_wrong_default_is_rejected():
    with pytest.raises(AssertionError, match="expected"):
        VersionDefault.verify_default_version("1.1.0", ["1.2.0 (Latest)", "1.1.0"], LATEST)


def test_missing_label_on_official_release_is_rejected():
    with pytest.raises(AssertionError, match="lacks"):
        VersionDefault.verify_default_version("1.2.0", ["1.2.0"], LATEST)


def test_label_on_prerelease_is_rejected():
    with pytest.raises(AssertionError, match="wrongly carries"):
        VersionDefault.verify_default_version(
            "1.2.0-rc1 (Latest)", ["1.2.0-rc1 (Latest)"], LATEST
        )


def test_version_metadata_does_not_count_as_the_badge():
    with pytest.raises(AssertionError, match="lacks"):
        VersionDefault.verify_default_version("1.2.3+Latest", ["1.2.3+Latest"], LATEST)


def test_option_texts_follow_the_listbox_order(monkeypatch):
    texts = {"h1": "1.3.0-rc1", "h2": "1.2.0 (Latest)", "h3": "1.1.0 (Unsupported)"}

    def run_keyword(name, *args):
        if name == "Get Elements":
            assert args == ("css=option-selector",)
            return ["h1", "h2", "h3"]
        assert name == "Get Text"
        return texts[args[0]]

    monkeypatch.setattr(module, "BuiltIn", lambda: MagicMock(run_keyword=run_keyword))
    assert VersionDefault.get_open_select_option_texts("css=option-selector") == [
        "1.3.0-rc1",
        "1.2.0 (Latest)",
        "1.1.0 (Unsupported)",
    ]


def test_no_options_yield_an_empty_list(monkeypatch):
    run_keyword = lambda name, *args: [] if name == "Get Elements" else None  # noqa: E731
    monkeypatch.setattr(module, "BuiltIn", lambda: MagicMock(run_keyword=run_keyword))
    assert VersionDefault.get_open_select_option_texts("css=x") == []


def test_unsupported_official_release_does_not_count_as_badge_source():
    options = ["1.3.0 (Unsupported)", "1.2.0-rc1"]
    assert not VersionDefault.has_ready_official_release(options)
    VersionDefault.verify_default_version("1.2.0-rc1", options, LATEST)
