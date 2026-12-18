# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Fail-fast Hugging Face token checks for scenarios that start gated downloads."""

from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import quote, urlparse

import requests
from robot.api.deco import keyword
from robot.api.types import Secret

_HF_API = "https://huggingface.co/api"
_TIMEOUT_SECONDS = 10


def _plaintext(token: object) -> str:
    return str(getattr(token, "value", token) or "")


def _mapping(token_by_model: object) -> dict:
    raw = _plaintext(token_by_model).strip()
    if not raw:
        return {}
    try:
        mapping = json.loads(raw)
    except ValueError:
        raise AssertionError("HF_TOKEN_BY_MODEL is not valid JSON (expected {model: token})") from None
    if not isinstance(mapping, dict):
        raise TypeError("HF_TOKEN_BY_MODEL must be a JSON object of model name to token")
    if any(not isinstance(name, str) or not isinstance(token, str) for name, token in mapping.items()):
        raise TypeError("HF_TOKEN_BY_MODEL must map model names to string tokens")
    return mapping


@keyword("Hugging Face Token For Model")
def hugging_face_token_for_model(default_token: object, model: str, token_by_model: object = "") -> Secret:
    """Return the token mapped to ``model``, else the default token, as a masked Robot Secret.

    ``token_by_model`` is a JSON object of model name to token (the HF_TOKEN_BY_MODEL secret), for
    gated models that no single token can read. Malformed JSON fails without echoing its content.
    """
    mapping = _mapping(token_by_model)
    if mapping.get(model):
        return Secret(str(mapping[model]))
    return Secret(_plaintext(default_token))


@keyword("Hugging Face Token Secret Name For Model")
def hugging_face_token_secret_name_for_model(base_name: str, model: str, token_by_model: object = "") -> str:
    """Name the project secret that holds the token for ``model``.

    A model with its own mapped token gets its own secret, so two models sharing a project cannot
    overwrite each other's token; every other model keeps the shared ``base_name`` secret.
    """
    if not _mapping(token_by_model).get(model):
        return base_name
    slug = re.sub(r"[^a-z0-9]+", "-", model.lower()).strip("-")
    digest = hashlib.sha256(model.encode()).hexdigest()[:6]
    return f"{base_name}-{slug[:40].strip('-')}-{digest}"


@keyword("Optional Hugging Face Token Secret Name")
def optional_hugging_face_token_secret_name(secret_name: object = "") -> str | None:
    """The project token secret to send with a Hub request, or None when the scenario has none."""
    return str(secret_name).strip() or None


_REPO_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*")


def _repo_id_of(source: str) -> str | None:
    """The ``owner/name`` repo ID a source names, or None when it is not a well-formed Hub source."""
    text = str(source).strip()
    if "://" in text:
        try:
            parsed = urlparse(text)
            host = parsed.hostname
        except ValueError:
            return None
        if parsed.scheme not in ("http", "https") or host not in ("huggingface.co", "hf.co"):
            return None
        path = parsed.path
        parts = [part for part in path.split("/") if part]
        if len(parts) > 2 and parts[2] not in ("tree", "blob", "resolve"):
            return None
        text = "/".join(parts[:2])
    return text if _REPO_ID.fullmatch(text) else None


@keyword("Token Secret For Public Source")
def token_secret_for_public_source(source: str, public_repo: str, secret_name: object = "") -> str | None:
    """The project token secret to send for ``source``, only when it is the shared public test repo.

    Negative scenarios (a gated repo that must be refused without a token, a malformed source) keep
    an anonymous request, so only the public fixture repo is authenticated.
    """
    if _repo_id_of(source) != public_repo:
        return None
    return optional_hugging_face_token_secret_name(secret_name)


@keyword("Onboard Options With Token Secret")
def onboard_options_with_token_secret(options: dict, source: str, public_repo: str, secret_name: object = "") -> dict:
    """``options`` with the project token secret added for the public repo unless one was given."""
    if options.get("hf_token_secret_name") is not None:
        return dict(options)
    secret = token_secret_for_public_source(source, public_repo, secret_name)
    return {**options, "hf_token_secret_name": secret} if secret else dict(options)


@keyword("Hugging Face Token Should Read Model")
def hugging_face_token_should_read_model(token: object, model: str, verify_ssl: object = True) -> None:
    """Fail within seconds, naming the missing item, unless the token can read the model.

    The token is never part of a message: it is sent only in the Authorization header.
    ``verify_ssl`` carries the run's ${VERIFY_SSL} so TLS-intercepting networks behave like the other calls.
    """
    verify = str(verify_ssl).strip().upper() not in ("FALSE", "0", "NO", "")
    secret = _plaintext(token)
    if not secret:
        raise AssertionError(
            f"No Hugging Face token: {model} is gated, so the run needs one. "
            'Provide it via the HF_TOKEN env var or --variable "HF_TOKEN: Secret:...".'
        )
    headers = {"Authorization": f"Bearer {secret}"}
    whoami = _get(f"{_HF_API}/whoami-v2", headers, verify)
    if whoami in (401, 403):
        raise AssertionError(f"Hugging Face token rejected: whoami-v2 answered {whoami}")
    if whoami != 200:
        raise AssertionError(f"Cannot verify the Hugging Face token: whoami-v2 answered {whoami}")
    # auth-check proves permission to download; the model-info endpoint answers 200 with public
    # metadata for a gated repository even when the token has no access to its weights.
    access = _get(f"{_HF_API}/models/{quote(model, safe='/')}/auth-check", headers, verify)
    if access in (401, 403, 404):
        raise AssertionError(f"Hugging Face token has no access to {model} (answered {access})")
    if access != 200:
        raise AssertionError(f"Cannot verify access to {model}: Hugging Face answered {access}")


def _get(url: str, headers: dict[str, str], verify: bool) -> int:
    try:
        return requests.get(
            url, headers=headers, timeout=_TIMEOUT_SECONDS, allow_redirects=False, verify=verify
        ).status_code
    except requests.RequestException as error:
        raise AssertionError(f"Cannot reach Hugging Face ({type(error).__name__})") from None
