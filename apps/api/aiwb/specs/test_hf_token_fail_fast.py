# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Fail-fast contracts: gated fine-tuning checks its token in seconds, and terminal states end waits."""

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import requests
import robot

SPECS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SPECS_DIR / "libraries"))

import AIMModelHelper  # noqa: E402
import HuggingFaceAccess  # noqa: E402

TOKEN = "hf_dummy_token_value"


class _Secret:
    value = TOKEN

    def __str__(self):
        return "***"


VERIFY_EXPECTED = [True]


def _answers(monkeypatch, table):
    def fake_get(url, **kwargs):
        assert kwargs["allow_redirects"] is False
        assert kwargs["verify"] is VERIFY_EXPECTED[0]
        return type("R", (), {"status_code": table[url]})()

    monkeypatch.setattr(HuggingFaceAccess.requests, "get", fake_get)


WHOAMI = "https://huggingface.co/api/whoami-v2"
MODEL = "https://huggingface.co/api/models/example/gated/auth-check"
METADATA = "https://huggingface.co/api/models/example/gated"


def test_accepted_token_with_model_access_passes(monkeypatch):
    _answers(monkeypatch, {WHOAMI: 200, MODEL: 200})
    HuggingFaceAccess.hugging_face_token_should_read_model(_Secret(), "example/gated")


def test_each_gated_model_gets_the_token_mapped_to_it_else_the_default():
    mapping = json.dumps({"org/a": "tok-a", "org/b": "tok-b"})
    pick = HuggingFaceAccess.hugging_face_token_for_model
    assert pick("default", "org/a", mapping).value == "tok-a"
    assert pick("default", "org/b", mapping).value == "tok-b"
    assert pick("default", "org/other", mapping).value == "default"
    assert pick("default", "org/a", "").value == "default"


def test_models_sharing_a_project_get_distinct_secrets_only_when_their_tokens_differ():
    mapping = json.dumps({"org/a": "tok-a", "org/b": "tok-b"})
    name = HuggingFaceAccess.hugging_face_token_secret_name_for_model
    a, b = name("huggingface-token", "org/a", mapping), name("huggingface-token", "org/b", mapping)
    assert a != b
    assert "huggingface-token" in a and len(a) <= 63
    assert name("huggingface-token", "org/other", mapping) == "huggingface-token"
    assert name("huggingface-token", "org/a", "") == "huggingface-token"
    assert name("huggingface-token", "org/a", mapping) == a


def test_a_scenario_without_a_project_token_secret_sends_none():
    optional = HuggingFaceAccess.optional_hugging_face_token_secret_name
    assert optional("") is None
    assert optional("  ") is None
    assert optional("huggingface-token") == "huggingface-token"


def test_only_the_public_fixture_repo_is_previewed_with_the_project_token_secret():
    pick = HuggingFaceAccess.token_secret_for_public_source
    public = "Qwen/Qwen2.5-0.5B-Instruct"
    assert pick(public, public, "huggingface-token") == "huggingface-token"
    assert pick(f"https://huggingface.co/{public}/tree/main", public, "huggingface-token") == "huggingface-token"
    assert pick(public, public, "") is None
    assert pick("org/gated-model", public, "huggingface-token") is None
    assert pick("not-a-valid-source", public, "huggingface-token") is None
    assert pick(f"{public}-evil", public, "huggingface-token") is None
    assert pick(f"evil/{public}", public, "huggingface-token") is None
    assert pick(f"https://evil.example/{public}", public, "huggingface-token") is None
    assert pick(f"https://evil.example/x?u=https://huggingface.co/{public}", public, "huggingface-token") is None
    assert pick(f"https://huggingface.co/other/{public}", public, "huggingface-token") is None
    assert pick(f"{public} extra", public, "huggingface-token") is None
    assert pick(f"https:///{public}", public, "huggingface-token") is None
    assert pick(f"hf://huggingface.co/{public}", public, "huggingface-token") is None
    assert pick(f"https://[bad/{public}", public, "huggingface-token") is None


def test_onboard_gets_the_project_token_secret_unless_the_caller_named_one():
    add = HuggingFaceAccess.onboard_options_with_token_secret
    public = "Qwen/Qwen2.5-0.5B-Instruct"
    assert add({}, public, public, "huggingface-token") == {"hf_token_secret_name": "huggingface-token"}
    assert add({"hf_token_secret_name": "hf-token-onboard"}, public, public, "huggingface-token") == {
        "hf_token_secret_name": "hf-token-onboard"
    }
    assert add({"custom_profile": {"a": 1}}, public, public, "") == {"custom_profile": {"a": 1}}
    assert add({}, "org/other", public, "huggingface-token") == {}


def test_malformed_token_mapping_fails_without_echoing_it():
    with pytest.raises(AssertionError) as error:
        HuggingFaceAccess.hugging_face_token_for_model("d", "org/a", "{secret-ish")
    assert "secret-ish" not in str(error.value)
    with pytest.raises(TypeError, match="JSON object"):
        HuggingFaceAccess.hugging_face_token_for_model("d", "org/a", "[1]")
    with pytest.raises(TypeError, match="string tokens"):
        HuggingFaceAccess.hugging_face_token_for_model("d", "org/a", '{"org/a": 1}')


def test_absent_token_names_the_missing_token_without_calling_hugging_face(monkeypatch):
    _answers(monkeypatch, {})
    with pytest.raises(AssertionError, match="No Hugging Face token: example/gated"):
        HuggingFaceAccess.hugging_face_token_should_read_model("", "example/gated")


def test_rejected_token_is_named(monkeypatch):
    _answers(monkeypatch, {WHOAMI: 401})
    with pytest.raises(AssertionError, match="token rejected") as error:
        HuggingFaceAccess.hugging_face_token_should_read_model(_Secret(), "example/gated")
    assert TOKEN not in str(error.value)


def test_token_without_model_access_names_the_model(monkeypatch):
    _answers(monkeypatch, {WHOAMI: 200, MODEL: 403})
    with pytest.raises(AssertionError, match="no access to example/gated"):
        HuggingFaceAccess.hugging_face_token_should_read_model(_Secret(), "example/gated")


def test_public_metadata_does_not_prove_access(monkeypatch):
    _answers(monkeypatch, {WHOAMI: 200, METADATA: 200, MODEL: 403})
    with pytest.raises(AssertionError, match="no access to example/gated"):
        HuggingFaceAccess.hugging_face_token_should_read_model(_Secret(), "example/gated")


def test_unreachable_hugging_face_is_not_a_pass(monkeypatch):
    def boom(url, **kwargs):
        raise requests.ConnectionError(TOKEN)

    monkeypatch.setattr(HuggingFaceAccess.requests, "get", boom)
    with pytest.raises(AssertionError, match="Cannot reach Hugging Face") as error:
        HuggingFaceAccess.hugging_face_token_should_read_model(_Secret(), "example/gated")
    assert TOKEN not in str(error.value)


def _run_robot(tmp_path, body):
    suite = tmp_path / "terminal.robot"
    suite.write_text(textwrap.dedent(body))
    started = subprocess.run(
        [
            sys.executable,
            "-m",
            "robot",
            "--pythonpath",
            str(SPECS_DIR / "libraries"),
            "--output",
            "NONE",
            "--log",
            "NONE",
            "--report",
            "NONE",
            str(suite),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return started.stdout


def test_terminal_failure_ends_a_wait_at_once_and_a_plain_failure_does_not(tmp_path):
    out = _run_robot(
        tmp_path,
        """\
        *** Settings ***
        Library    AIMModelHelper

        *** Test Cases ***
        Terminal
            Wait Until Keyword Succeeds    20 sec    1 sec    Poll terminal
        Plain
            Wait Until Keyword Succeeds    3 sec    1 sec    Poll plain

        *** Keywords ***
        Poll terminal
            Fail Without Retry    job Failed
        Poll plain
            Fail    job Failed
        """,
    )
    assert "failed after retrying" in out  # Plain waited out its window
    assert "Terminal" in out and "job Failed" in out
    assert "retrying for 20 seconds" not in out  # Terminal never waited


@pytest.mark.parametrize(
    ("resource", "keyword", "needle"),
    [
        ("aiwb_models.resource", "Finetuning workload status should be", "Fail Without Retry"),
        (
            "aiwb_custom_models.resource",
            "Custom model status should be",
            "Fail Without Retry If Custom Model Onboarding Is Terminal",
        ),
    ],
)
def test_polled_status_keywords_end_the_wait_on_terminal_states(resource, keyword, needle):
    text = (SPECS_DIR / "resources" / resource).read_text()
    block = text.split(f"\n{keyword}\n", 1)[1].split("\n\n", 1)[0]
    assert needle in block
    assert "Fail Without Retry" in block
    # Decisions live in the Python library; the resource only composes keywords.
    assert "IF" not in block.split("\n    [Arguments]", 1)[-1] or resource == "aiwb_models.resource"


def test_gated_selection_proves_the_token_before_any_job_is_submitted():
    text = (SPECS_DIR / "resources" / "aiwb_models.resource").read_text()
    selector = text.split("\nGet smallest finetunable catalog model\n", 1)[1].split("\n\n", 1)[0]
    assert "A required HuggingFace token is available for a gated base model" in selector
    helper = text.split("\nA required HuggingFace token is available for a gated base model\n", 1)[1].split("\n\n", 1)[
        0
    ]
    assert helper.index("Hugging Face Token Should Read Model") < helper.index(
        "HuggingFace token secret exists in namespace"
    )
    assert "hfTokenSecretName=${secret}" in text


def test_full_training_selection_proves_the_token_too():
    text = (SPECS_DIR / "resources" / "aiwb_models.resource").read_text()
    selector = text.split("\nA base model that cannot produce an adapter is offered\n", 1)[1].split("\n\n", 1)[0]
    assert "A required HuggingFace token is available for a gated base model" in selector
    assert selector.index("A required HuggingFace token is available") < selector.index(
        "VAR    ${TEST_FULL_TRAINING_BASE_MODEL}"
    )


def _secret_chosen_by_robot(tmp_path, models):
    """Executes the real keyword through Robot (token proof and secret steps stubbed) and returns the secret it picked."""
    text = (SPECS_DIR / "resources" / "aiwb_models.resource").read_text()
    name = "A required HuggingFace token is available for a gated base model"
    keyword = name + "\n" + text.split(f"\n{name}\n", 1)[1].split("\n\n", 1)[0]
    suite = tmp_path / "gate.robot"
    suite.write_text(
        "*** Variables ***\n${HF_TOKEN}    dummy\n${HF_TOKEN_BY_MODEL}    ${EMPTY}\n${VERIFY_SSL}    ${TRUE}\n${HF_TOKEN_SECRET_NAME}    the-secret\n\n"
        "*** Test Cases ***\nGate\n"
        f"    ${{models}}=    Evaluate    {models!r}\n"
        f"    {name}    ${{models}}    org/gated\n"
        "    Log    CHOSEN=${TEST_FINETUNING_HF_TOKEN_SECRET}\n\n"
        "*** Keywords ***\n"
        "Hugging Face Token Secret Name For Model\n    [Arguments]    ${b}    ${m}    ${map}\n    RETURN    ${b}\n\n"
        "Hugging Face Token For Model\n    [Arguments]    ${d}    ${m}    ${map}\n    RETURN    ${d}\n\n"
        "Hugging Face Token Should Read Model\n    [Arguments]    ${t}    ${m}    ${verify}\n    No Operation\n\n"
        "HuggingFace token secret exists in namespace\n    [Arguments]    ${secret_name}    ${token}\n    No Operation\n\n"
        + keyword
        + "\n"
    )
    with open(tmp_path / "o.txt", "w") as console:
        rc = robot.run(str(suite), outputdir=str(tmp_path), stdout=console, report=None, log=None)
    xml = (tmp_path / "output.xml").read_text()
    assert rc == 0, (tmp_path / "o.txt").read_text() + xml
    return "the-secret" if "CHOSEN=the-secret" in xml else ""


def test_gated_keyword_executes_in_robot_for_gated_and_ungated_models(tmp_path):
    (tmp_path / "gated").mkdir()
    (tmp_path / "open").mkdir()
    gated = [{"canonicalName": "org/gated", "hfTokenRequired": True}]
    ungated = [
        {"canonicalName": "org/gated", "hfTokenRequired": False},
        {"canonicalName": "org/other", "hfTokenRequired": True},
    ]
    assert _secret_chosen_by_robot(tmp_path / "gated", gated) == "the-secret"
    assert _secret_chosen_by_robot(tmp_path / "open", ungated) == ""


def _condition_reader(monkeypatch, payload, returncode=0):
    monkeypatch.setattr(
        AIMModelHelper.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, returncode, stdout=payload, stderr=""),
    )
    return AIMModelHelper


def _model(*conditions):
    return json.dumps({"status": {"status": "Pending", "conditions": list(conditions)}})


def test_no_supported_profiles_is_read_from_the_controller_condition(monkeypatch):
    unsupported = {"type": "ManagedProfilesReady", "status": "False", "reason": "NoSupportedProfiles"}
    helper = _condition_reader(monkeypatch, _model(unsupported))
    assert helper.aimmodel_has_no_supported_profiles("m", "ns") is True


@pytest.mark.parametrize(
    "condition",
    [
        {"type": "ManagedProfilesReady", "status": "True", "reason": "NoSupportedProfiles"},
        {"type": "ManagedProfilesReady", "status": "False", "reason": "Pending"},
        {"type": "Ready", "status": "False", "reason": "NoSupportedProfiles"},
    ],
)
def test_other_conditions_keep_the_wait_polling(monkeypatch, condition):
    helper = _condition_reader(monkeypatch, _model(condition))
    assert helper.aimmodel_has_no_supported_profiles("m", "ns") is False


def test_an_unknown_condition_status_is_not_a_confirmed_terminal_failure(monkeypatch):
    for status in ("Unknown", None):
        condition = {"type": "ManagedProfilesReady", "reason": "NoSupportedProfiles"}
        if status:
            condition["status"] = status
        helper = _condition_reader(monkeypatch, _model(condition))
        assert helper.aimmodel_has_no_supported_profiles("m", "ns") is False


@pytest.mark.parametrize(
    ("state", "unsupported", "ends"),
    [("Failed", False, True), ("Pending", True, True), ("Pending", False, False), ("Ready", True, False)],
)
def test_custom_model_terminal_decision_lives_in_the_helper(monkeypatch, state, unsupported, ends):
    monkeypatch.setattr(AIMModelHelper, "aimmodel_has_no_supported_profiles", lambda *_: unsupported)
    if ends:
        with pytest.raises(AIMModelHelper.ExecutionFailed):
            AIMModelHelper.fail_without_retry_if_custom_model_terminal(state, "Ready", "m", "ns")
    else:
        AIMModelHelper.fail_without_retry_if_custom_model_terminal(state, "Ready", "m", "ns")


def test_an_unreadable_model_keeps_the_wait_polling(monkeypatch):
    assert _condition_reader(monkeypatch, "", returncode=1).aimmodel_has_no_supported_profiles("m", "ns") is False
    assert _condition_reader(monkeypatch, "not json").aimmodel_has_no_supported_profiles("m", "ns") is False


def _reused_output_chosen_by_robot(tmp_path, base_model_preset):
    """Runs the real keyword with the catalog read stubbed; returns the output it cached for the suite."""
    text = (SPECS_DIR / "resources" / "aiwb_models.resource").read_text()
    name = "Expected output of a reused finetuning workload is known"
    keyword = name + "\n" + text.split(f"\n{name}\n", 1)[1].split("\n\n", 1)[0]
    preset = "    VAR    ${TEST_FINETUNING_BASE_MODEL}    org/lora    scope=TEST\n" if base_model_preset else ""
    suite = tmp_path / "reused.robot"
    suite.write_text(
        "*** Variables ***\n${_CACHED_FINETUNING_OUTPUT}    ${None}\n\n"
        "*** Test Cases ***\nReused\n"
        f"{preset}"
        "    VAR    ${TEST_FINETUNING_OUTPUT}    ${None}    scope=TEST\n"
        f"    {name}\n"
        "    Log    CACHED=${_CACHED_FINETUNING_OUTPUT}\n\n"
        "*** Keywords ***\n"
        "Get smallest finetunable catalog model\n"
        "    ${cached}=    Get Variable Value    ${TEST_FINETUNING_BASE_MODEL}    ${None}\n"
        "    IF    $cached is not None    RETURN    ${cached}\n"
        "    VAR    ${TEST_FINETUNING_BASE_MODEL}    org/lora    scope=TEST\n"
        "    VAR    ${TEST_FINETUNING_OUTPUT}    merged    scope=TEST\n"
        "    RETURN    org/lora\n\n"
        "Get finetunable models\n    [Arguments]    ${expected_status}=200\n"
        "    ${r}=    Evaluate    type('R', (), {'json': lambda self: {'data': [{'canonicalName': 'org/lora'}]}})()\n"
        "    RETURN    ${r}\n\n"
        "Get Finetunable Model Training Type\n    [Arguments]    ${models}    ${name}\n    RETURN    lora\n\n"
        + keyword
        + "\n"
    )
    with open(tmp_path / "o.txt", "w") as console:
        rc = robot.run(str(suite), outputdir=str(tmp_path), stdout=console, report=None, log=None)
    xml = (tmp_path / "output.xml").read_text()
    assert rc == 0, (tmp_path / "o.txt").read_text()
    return xml


@pytest.mark.parametrize("base_model_preset", [False, True])
def test_a_reused_workloads_expected_output_is_known_even_when_the_base_model_is_already_cached(
    tmp_path, base_model_preset
):
    assert "CACHED=merged" in _reused_output_chosen_by_robot(tmp_path, base_model_preset)


def test_verify_ssl_setting_reaches_every_hugging_face_call(monkeypatch):
    _answers(monkeypatch, {WHOAMI: 200, MODEL: 200})
    VERIFY_EXPECTED[0] = False
    try:
        HuggingFaceAccess.hugging_face_token_should_read_model(_Secret(), "example/gated", "FALSE")
    finally:
        VERIFY_EXPECTED[0] = True


def test_selected_token_never_reaches_robot_logs(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "default-secret-value")
    monkeypatch.setenv("HF_TOKEN_BY_MODEL", '{"org/a": "mapped-secret-value"}')
    suite = tmp_path / "leak.robot"
    suite.write_text(
        f"*** Settings ***\nLibrary    {SPECS_DIR / 'libraries' / 'HuggingFaceAccess.py'}\n\n"
        "*** Variables ***\n${HF_TOKEN: Secret}    %{HF_TOKEN=}\n"
        "${HF_TOKEN_BY_MODEL: Secret}    %{HF_TOKEN_BY_MODEL=}\n\n"
        "*** Test Cases ***\nSelect\n"
        "    ${mapped}=    Hugging Face Token For Model    ${HF_TOKEN}    org/a    ${HF_TOKEN_BY_MODEL}\n"
        "    ${other}=    Hugging Face Token For Model    ${HF_TOKEN}    org/b    ${HF_TOKEN_BY_MODEL}\n"
    )
    with open(tmp_path / "o.txt", "w") as console:
        rc = robot.run(str(suite), outputdir=str(tmp_path), stdout=console, report=None, log=None)
    assert rc == 0, (tmp_path / "o.txt").read_text()
    logged = (tmp_path / "output.xml").read_text() + (tmp_path / "o.txt").read_text()
    assert "mapped-secret-value" not in logged
    assert "default-secret-value" not in logged


def test_no_sender_provisions_the_default_token_so_a_mapping_only_run_works():
    text = (SPECS_DIR / "resources" / "aiwb_models.resource").read_text()
    assert "Attach HF Token Secret If Required" not in text
    assert "The gated base model token is added to" in text
