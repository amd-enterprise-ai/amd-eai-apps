# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for the AI Gateway response assertions: backend origin (multipart scenario), the
Anthropic message shape (Messages scenario) and the Anthropic model listing (listing scenario).

The scenario it guards runs only on a GPU cluster, so this is the only place the judgment
can be exercised on demand. Each case below is a response the gateway or a model really
produces on the header-less inference path.
"""

import re
from pathlib import Path

import pytest
import requests
from GatewayAssertions import (
    response_should_be_an_anthropic_message,
    response_should_be_an_anthropic_model_list_containing,
    response_should_come_from_the_model,
)


def _response(status: int, body: str) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response._content = body.encode()
    return response


def test_a_chat_model_refusing_an_audio_path_is_a_model_answer():
    """vLLM answers an unsupported endpoint with its error model, which FastAPI serialises at 200."""
    response_should_come_from_the_model(
        _response(
            200,
            '{"error":{"message":"The model does not support Transcriptions API",'
            '"type":"BadRequestError","param":null,"code":400}}',
        )
    )


def test_a_transcription_result_is_a_model_answer():
    response_should_come_from_the_model(_response(200, '{"text":"hello"}'))


def test_a_model_error_at_400_is_a_model_answer():
    response_should_come_from_the_model(_response(400, '{"error":{"message":"bad audio"}}'))


def test_a_model_404_carrying_an_error_object_is_a_model_answer():
    response_should_come_from_the_model(_response(404, '{"error":{"message":"not found"}}'))


def test_an_empty_routing_failure_is_rejected():
    """A request that matched no route returns an empty body — nothing answered it."""
    with pytest.raises(AssertionError, match="not JSON"):
        response_should_come_from_the_model(_response(404, ""))


def test_the_body_aware_authorizer_refusal_is_rejected():
    with pytest.raises(AssertionError, match="not JSON"):
        response_should_come_from_the_model(_response(400, "invalid json body"))


def test_the_endpoint_picker_refusal_is_rejected():
    with pytest.raises(AssertionError, match="not JSON"):
        response_should_come_from_the_model(
            _response(400, "inference error: BadRequest - error unmarshaling request bodyMap")
        )


@pytest.mark.parametrize("status", [401, 403])
def test_an_ext_authz_denial_is_rejected_despite_a_json_body(status):
    """The denial is OpenAI-shaped, so only the status separates it from a model answer.

    Both statuses, because the module excludes both and a tuple widened to admit either would
    otherwise pass: an ext_authz denial answers 401 for a missing or unparseable key and 403 for
    a key that parsed but is not authorized, and this guard has to refuse both as model answers.
    """
    with pytest.raises(AssertionError, match="no model produces"):
        response_should_come_from_the_model(_response(status, '{"error":{"message":"denied"}}'))


def test_a_gateway_5xx_is_rejected_despite_a_json_body():
    with pytest.raises(AssertionError, match="no model produces"):
        response_should_come_from_the_model(_response(503, '{"error":{"message":"no healthy upstream"}}'))


def test_a_json_body_that_is_not_an_openai_reply_is_rejected():
    with pytest.raises(AssertionError, match="not an OpenAI-shaped reply"):
        response_should_come_from_the_model(_response(200, '{"ok":true}'))


def test_an_error_field_that_is_not_an_object_is_rejected():
    """A bare string `error` is not the OpenAI envelope and must not be read as one."""
    with pytest.raises(AssertionError, match="not an OpenAI-shaped reply"):
        response_should_come_from_the_model(_response(200, '{"error":"boom"}'))


def test_a_json_list_is_rejected():
    with pytest.raises(AssertionError, match="not an OpenAI-shaped reply"):
        response_should_come_from_the_model(_response(200, "[]"))


def test_an_error_object_without_a_message_is_rejected():
    """An `error` with no message is not the OpenAI envelope.

    Pins the second half of the shape check: a bare `{"error": {}}` carries no statement of what
    went wrong, and accepting it would let any JSON object with an `error` key read as a model
    answer.
    """
    with pytest.raises(AssertionError, match="not an OpenAI-shaped reply"):
        response_should_come_from_the_model(_response(400, '{"error":{"code":400}}'))


def test_the_gateway_catch_all_is_rejected():
    """The catch-all answers in plain text, so the shape check refuses it on its own.

    The scenario also matches the catch-all's wording explicitly, to name the component in the
    failure message — but that wording belongs to Envoy AI Gateway and can change, so the origin
    judgement must not depend on it.
    """
    with pytest.raises(AssertionError, match="not JSON"):
        response_should_come_from_the_model(_response(404, "No matching route found"))


def test_an_anthropic_message_with_content_passes():
    response_should_be_an_anthropic_message(
        _response(200, '{"type":"message","role":"assistant","content":[{"type":"text","text":"hi"}]}')
    )


@pytest.mark.parametrize(
    ("status", "body", "match"),
    [
        # The endpoint picker refusing the request as a legacy completion is plain text at 400.
        (400, "invalid completions request: must have prompt field", "Expected 200, got 400"),
        (200, "upstream connect error", "non-JSON"),
        # An untranslated OpenAI reply means the gateway did not translate back to Anthropic.
        (200, '{"object":"chat.completion","choices":[{"message":{"content":"hi"}}]}', "Expected an Anthropic"),
        (200, '[{"type":"message"}]', "Expected an Anthropic"),
        (200, '{"type":"message","content":[]}', "should carry content"),
        (200, '{"type":"message"}', "should carry content"),
    ],
)
def test_a_reply_that_is_not_an_anthropic_message_with_content_is_rejected(status, body, match):
    with pytest.raises(AssertionError, match=match):
        response_should_be_an_anthropic_message(_response(status, body))


def test_the_anthropic_message_request_budgets_room_for_reasoning():
    """A reasoning model spends its budget thinking; 10 tokens ends the reply with null content."""
    resource = (Path(__file__).parent / "resources" / "api" / "ai_gateway.resource").read_text()
    declared = re.search(r"^\$\{ANTHROPIC_MESSAGE_MAX_TOKENS}\s+\$\{(\d+)}", resource, re.M)
    assert declared and int(declared.group(1)) >= 256
    block = resource[resource.index("Send Anthropic Message To AI Gateway") :]
    assert "max_tokens=${ANTHROPIC_MESSAGE_MAX_TOKENS}" in block


_ANTHROPIC_LIST = (
    '{"data":[{"type":"model","id":"m","display_name":"m","created_at":"2026-01-01T00:00:00Z"}],'
    '"has_more":false,"first_id":"m","last_id":"m"}'
)


@pytest.mark.parametrize("status", [200, 203])
def test_an_anthropic_model_list_containing_the_model_passes(status):
    response_should_be_an_anthropic_model_list_containing(_response(status, _ANTHROPIC_LIST), "m")


@pytest.mark.parametrize(
    ("status", "body", "match"),
    [
        (401, "missing api key", "Expected 200 or 203"),
        (203, "upstream connect error", "non-JSON"),
        # The OpenAI listing an Anthropic client cannot page through, even though it names the model.
        (203, '{"object":"list","data":[{"id":"m","object":"model"}]}', "data and has_more"),
        (203, '{"data":[{"id":"m","object":"model"}],"has_more":false}', "type model"),
        (203, _ANTHROPIC_LIST.replace('"id":"m"', '"id":"other"'), "not in the Anthropic model list"),
    ],
)
def test_a_listing_that_is_not_an_anthropic_list_with_the_model_is_rejected(status, body, match):
    with pytest.raises(AssertionError, match=match):
        response_should_be_an_anthropic_model_list_containing(_response(status, body), "m")
