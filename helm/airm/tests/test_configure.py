#!/usr/bin/env python3
# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Contract tests for AIRM post-install configuration."""

from __future__ import annotations

import json
import os
import pathlib
import re
import subprocess
import unittest

CONFIGURE_SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "charts" / "airm-api" / "files" / "configure.sh"

# A missed initial secret-store sync must recover well inside a workload's startup budget,
# so the credentials secret has to be re-polled at least once a minute.
MAX_POLL_SECONDS = 60

UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600}


def duration_seconds(value: str) -> int | None:
    """Converts an ExternalSecret duration such as ``15s`` or ``1h`` to seconds."""
    match = re.fullmatch(r"(\d+)([smh])", value)
    if match is None:
        return None
    return int(match.group(1)) * UNIT_SECONDS[match.group(2)]


def script_timeout(script: str) -> int:
    """The script's wait budget in seconds, tolerating a trailing comment on the assignment."""
    match = re.search(r"^TIMEOUT=(\d+)\s*(?:#.*)?$", script, re.MULTILINE)
    if match is None:
        raise LookupError("configure.sh declares no TIMEOUT")
    return int(match.group(1))


def create_secret_manifest_field(script: str) -> str:
    """The value posted as ``manifest`` by the call that creates the secret.

    Scoped to that request's body, so a ``"manifest":`` anywhere else in the script cannot
    stand in for it.
    """
    create = re.search(r'POST\W+"\$\{AIRM_API_URL\}/v1/secrets"', script)
    if create is None:
        raise LookupError("the create-secret call was not found")
    body_end = script.find("}')", create.end())
    body = script[create.end() :] if body_end < 0 else script[create.end() : body_end]
    payload = re.search(r'^\s*"manifest":\s*(.+)$', body, re.MULTILINE)
    if payload is None:
        raise LookupError("the create-secret call posts no manifest field")
    return payload.group(1)


def secret_status_assignment(script: str) -> re.Match[str]:
    """The poll loop's status assignment, which both extractors anchor on.

    Required to be unique: a second assignment elsewhere would let the extractors validate the
    wrong loop and report green while the real one is broken.
    """
    matches = list(re.finditer(r"^\s*SECRET_STATUS=\$\(", script, re.MULTILINE))
    if len(matches) != 1:
        raise LookupError(f"expected exactly one secret status assignment, found {len(matches)}")
    return matches[0]


def sync_guard_source(script: str) -> str:
    """The code between the secret sync poll loop and the storage lookup that follows it.

    Located by the loop's status assignment and its closing ``done`` statement rather than by
    log text, so rewording a message or a comment ending in "done" cannot move the extract.
    """
    poll = secret_status_assignment(script)
    loop_close = re.compile(r"^\s*done\s*$", re.MULTILINE).search(script, poll.end())
    if loop_close is None:
        raise LookupError("secret sync poll loop is never closed")
    storage = re.compile(r"^\s*STORAGE_IN_PROJECT=", re.MULTILINE).search(script, loop_close.end())
    if storage is None:
        raise LookupError("storage lookup not found after the secret sync loop")
    guard = script[loop_close.end() : storage.start()]
    if not guard.strip():
        raise LookupError("no guard between the secret sync loop and storage creation")
    return guard


def sync_poll_source(script: str) -> str:
    """The secret sync poll loop itself, from its ``for`` header to its closing ``done``.

    The script has several identical loop headers, so the one owning the status assignment is
    found by searching backwards from it.
    """
    poll = secret_status_assignment(script)
    headers = list(re.finditer(r"^\s*for \(\(.*\)\); do\s*$", script[: poll.start()], re.MULTILINE))
    if not headers:
        raise LookupError("secret sync poll loop has no header")
    loop_close = re.compile(r"^\s*done\s*$", re.MULTILINE).search(script, poll.end())
    if loop_close is None:
        raise LookupError("secret sync poll loop is never closed")
    return script[headers[-1].start() : loop_close.end()]


class ConfigureScriptTest(unittest.TestCase):
    def test_minio_credentials_poll_promptly(self) -> None:
        """The credentials secret must poll often enough to recover promptly."""
        script = CONFIGURE_SCRIPT.read_text()
        self._assert_credentials_step_is_delivered(script)
        # The manifest ends where the next resource's name is declared, so the assertion
        # cannot drift onto an unrelated secret.
        start = script.find('SECRET_NAME="minio-credentials-fetcher"')
        if start < 0:
            self.fail("minio-credentials-fetcher manifest not found")
        end = script.find("SECRET_NAME=", start + 1)
        manifest = script[start:] if end < 0 else script[start:end]

        interval = re.search(r"^\s*refreshInterval:\s*(\S+)\s*$", manifest, re.MULTILINE)
        if interval is None:
            self.fail("minio-credentials-fetcher manifest declares no refreshInterval")

        seconds = duration_seconds(interval.group(1))
        if seconds is None:
            self.fail(f"unparsable refreshInterval: {interval.group(1)}")

        # Tie the bound to the script's own wait, so the assertion tracks the window it is
        # about instead of a constant that can drift away from it. The absolute cap stays on
        # top: the wait is 300s, and a retry that only just fits inside it is no use to a
        # workload that gave up long before.
        self.assertLess(seconds, script_timeout(script))
        self.assertLessEqual(seconds, MAX_POLL_SECONDS)

    def test_unsynced_credentials_stop_the_script(self) -> None:
        """A credential that never syncs must abort, not fall through into storage setup.

        Polling faster only helps a credential that is late. One that is wrong never syncs at
        all, and the failure to catch that is what lets storage be built around an unusable
        secret id.

        The guard's real shell source is executed with the values the poll loop would have
        left behind, followed by a marker standing in for the storage setup. Aborting means
        the marker is never reached: a guard that merely fails a command, or is deleted,
        commented out, or made unreachable, lets execution fall through and fails here.
        """
        script = CONFIGURE_SCRIPT.read_text()
        self._assert_credentials_step_is_delivered(script)
        guard = sync_guard_source(script)
        fell_through = "__STORAGE_SETUP_REACHED__"
        for status, secret_id, should_abort in (
            ("Synced", "abc123", False),
            ("Unassigned", "abc123", True),
            ("PartiallySynced", "abc123", True),
            ("SyncedError", "abc123", True),
            ("Pending", "abc123", True),
            ("", "", True),
            ("Synced", "", True),
            ("Synced", "null", True),
        ):
            with self.subTest(status=status, secret_id=secret_id):
                completed = subprocess.run(
                    ["bash", "-c", f"{guard}\necho {fell_through}\n"],
                    env={
                        "PATH": os.environ["PATH"],
                        "SECRET_STATUS": status,
                        "SECRET_ID": secret_id,
                        "SECRET_NAME": "minio-credentials-fetcher",
                        "TIMEOUT": "300",
                    },
                    capture_output=True,
                    text=True,
                )
                detail = (
                    f"status={status!r} id={secret_id!r} exited {completed.returncode}: "
                    f"{completed.stdout}{completed.stderr}"
                )
                if should_abort:
                    self.assertNotIn(fell_through, completed.stdout, detail)
                    self.assertNotEqual(completed.returncode, 0, detail)
                else:
                    self.assertIn(fell_through, completed.stdout, detail)
                    self.assertEqual(completed.returncode, 0, detail)

    def test_poll_waits_for_synced_only(self) -> None:
        """Only a synced credential ends the wait early; any other status uses the full budget.

        Ending the wait on a status that is not ready gives a late credential no time to
        arrive, so the job fails on a sync that would have succeeded moments later. Exit status
        cannot show this, because the guard after the loop fails either way, so the number of
        waits is counted instead. The real loop runs against stand-ins for the API call and
        the sleep.
        """
        loop = sync_poll_source(CONFIGURE_SCRIPT.read_text())
        stubs = 'curl() { printf "%s" "$RESP"; }\nsleep() { echo __WAITED__; }\n'
        timeout, interval = 10, 5
        full_budget = timeout // interval + 1
        for status, expected_waits in (
            ("Synced", 0),
            ("Unassigned", full_budget),
            ("PartiallySynced", full_budget),
            ("Pending", full_budget),
        ):
            with self.subTest(status=status):
                response = json.dumps({"data": [{"name": "minio-credentials-fetcher", "status": status, "id": "x"}]})
                completed = subprocess.run(
                    ["bash", "-c", f"{stubs}{loop}\n"],
                    env={
                        "PATH": os.environ["PATH"],
                        "RESP": response,
                        "SECRET_NAME": "minio-credentials-fetcher",
                        "TIMEOUT": str(timeout),
                        "SLEEP_INTERVAL": str(interval),
                    },
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(completed.returncode, 0, completed.stderr)
                self.assertEqual(completed.stdout.count("__WAITED__"), expected_waits, completed.stdout)

    def _assert_credentials_step_is_delivered(self, script: str) -> None:
        """The code under test must run and send the manifest it builds.

        Both behaviours above live in the provisioning function, so neither means anything if
        the call site disappears or the create call posts a literal instead of the rendered
        ExternalSecret carrying the interval.
        """
        # Anchored to a bare call on its own line: a mention inside an echo string, or a
        # commented-out call, must not satisfy this.
        if re.search(r"(?m)^\s*add_minio_secret_and_storage_to_project\s*$", script) is None:
            self.fail("the credentials provisioning step is never invoked")
        self.assertIn(
            "EXTERNAL_SECRET_MANIFEST",
            create_secret_manifest_field(script),
            "the posted manifest must be the rendered ExternalSecret, not a literal",
        )


class ScriptParsingTest(unittest.TestCase):
    """The extractors must survive edits that leave the script's behaviour unchanged."""

    def test_guard_extraction_ignores_log_text_and_comments(self) -> None:
        script = (
            "    for (( i=0; i<=TIMEOUT; i+=SLEEP_INTERVAL )); do\n"
            "        SECRET_STATUS=$(echo \"$SECRET_RESP\" | jq -r '.status')\n"
            '        if [ "$SECRET_STATUS" == "Synced" ]; then\n'
            '            echo "Credentials are available"\n'
            "            break\n"
            "        fi\n"
            "        # Not synced yet, so this round is done\n"
            "        sleep $SLEEP_INTERVAL\n"
            "    done\n"
            "\n"
            "    # The wait is done; decide what it means.\n"
            '    if [ "$SECRET_STATUS" != "Synced" ]; then\n'
            "        exit 1\n"
            "    fi\n"
            "\n"
            "    STORAGE_IN_PROJECT=$(true)\n"
        )
        guard = sync_guard_source(script)
        self.assertIn('if [ "$SECRET_STATUS" != "Synced" ]', guard)
        self.assertNotIn("sleep", guard)
        self.assertNotIn("STORAGE_IN_PROJECT", guard)

    def test_duplicate_status_assignment_is_rejected(self) -> None:
        script = "SECRET_STATUS=$(a)\n    SECRET_STATUS=$(b)\n"
        with self.assertRaisesRegex(LookupError, "exactly one"):
            secret_status_assignment(script)

    def test_timeout_tolerates_trailing_comment(self) -> None:
        self.assertEqual(script_timeout("TIMEOUT=300  # seconds\n"), 300)

    def test_manifest_field_comes_from_the_create_call(self) -> None:
        script = (
            "PAYLOAD='{\n"
            '    "manifest": "literal"\n'
            "}'\n"
            "curl -X 'POST' \\\n"
            '    "${AIRM_API_URL}/v1/secrets" \\\n'
            "    -d '{\n"
            '        "name": "x",\n'
            '        "manifest": \'"$(echo "$EXTERNAL_SECRET_MANIFEST" | jq -Rs .)"\'\n'
            "    }')\n"
        )
        self.assertIn("EXTERNAL_SECRET_MANIFEST", create_secret_manifest_field(script))


if __name__ == "__main__":
    unittest.main()
