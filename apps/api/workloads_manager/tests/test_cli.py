# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for how the CLI renders what the core layer reports."""

from click.testing import CliRunner

from tests.conftest import COPYRIGHT_HEADER, FakeRegistry
from workloads_manager.cli import cli
from workloads_manager.core import repository


def _rendered(output: str) -> str:
    # Console wrapping can split a message across lines; only whitespace is affected.
    return " ".join(output.split())


def test_init_reports_a_markup_hostile_pin_verbatim(workloads: FakeRegistry) -> None:
    """`wm init` quotes the pin file it rejected, so that value must survive rendering intact."""
    pin = "not-a-version[/][red]SPOOFED"
    workloads.write_pins(f"{COPYRIGHT_HEADER}\ndemo: '{pin}'\n")

    result = CliRunner().invoke(cli, ["init"])

    rendered = _rendered(result.output)
    assert result.exit_code == 1
    # Without escaping, rich consumes the tags and the diagnostic reports a value the
    # file does not contain - or raises MarkupError and loses the line altogether.
    assert pin in rendered
    # ...while the failure line's own markup must still be markup. Escaping the whole
    # f-string rather than just the message would satisfy the assertion above and
    # silently print the styling tags as literal text.
    assert "[bold red]" not in rendered


def test_init_lists_the_fetched_chart_versions(workloads: FakeRegistry) -> None:
    result = CliRunner().invoke(cli, ["init", "--skip-patches"])

    assert result.exit_code == 0
    assert "demo 1.0.0" in _rendered(result.output)


def test_update_reports_each_chart_and_a_newer_major_version(workloads: FakeRegistry) -> None:
    workloads.publish("demo", "2.0.0")

    result = CliRunner().invoke(cli, ["update"])

    rendered = _rendered(result.output)
    assert result.exit_code == 0
    assert "demo: 1.0.0 → 1.1.0" in rendered
    assert "demo 2.0.0 is available" in rendered


def test_update_reports_a_chart_with_no_release_yet(workloads: FakeRegistry) -> None:
    workloads.publish("dev-only", "0.1.0-dev.5")
    workloads.write_pins("dev-only: 0.1.0-dev.5\n")

    result = CliRunner().invoke(cli, ["update"])

    assert result.exit_code == 0
    assert "dev-only: no release published yet, kept at 0.1.0-dev.5" in _rendered(result.output)


def test_update_reports_a_chart_already_at_its_newest_release(workloads: FakeRegistry) -> None:
    workloads.write_pins(f"{COPYRIGHT_HEADER}\ndemo: 1.1.0\n")

    result = CliRunner().invoke(cli, ["update"])

    rendered = _rendered(result.output)
    assert result.exit_code == 0
    assert "demo: already at newest release 1.1.0" in rendered
    assert "is available" not in rendered


def test_update_exits_non_zero_when_the_registry_cannot_be_read(workloads: FakeRegistry) -> None:
    workloads.write_pins("missing: 1.0.0\n")

    result = CliRunner().invoke(cli, ["update"])

    assert result.exit_code == 1
    assert "silogenai/missing" in _rendered(result.output)


def test_status_warns_when_the_fetched_charts_do_not_match_the_pins(workloads: FakeRegistry) -> None:
    assert repository.initialize()["success"] is True
    workloads.write_pins(f"{COPYRIGHT_HEADER}\ndemo: 1.1.0\n")

    result = CliRunner().invoke(cli, ["status"])

    assert result.exit_code == 0
    assert "The fetched charts do not match the pins. Run 'wm init'." in _rendered(result.output)


def test_status_stays_quiet_when_the_fetched_charts_match_the_pins(workloads: FakeRegistry) -> None:
    assert repository.initialize()["success"] is True

    result = CliRunner().invoke(cli, ["status"])

    rendered = _rendered(result.output)
    assert result.exit_code == 0
    # The pinned and fetched columns, so an output without the charts table cannot pass.
    assert "demo │ 1.0.0 │ 1.0.0 │ abc1234" in rendered
    assert "do not match the pins" not in rendered


def test_status_survives_rich_markup_in_the_pin_file(workloads: FakeRegistry) -> None:
    """The status output quotes the pin file, so its contents must not be able to break rendering."""
    assert repository.initialize()["success"] is True
    workloads.write_pins(f"{COPYRIGHT_HEADER}\ndemo: 'not-a-version[/][bold red]'\n")

    result = CliRunner().invoke(cli, ["status"])

    rendered = _rendered(result.output)
    assert result.exit_code == 0
    assert "not-a-version[/][bold red]" in rendered
    assert "[bold yellow]" not in rendered
