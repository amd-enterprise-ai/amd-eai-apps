# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Full AIM profiles exchanged as YAML documents in the aim-build profile format.

A user downloads the profile a deployment runs, edits it, and deploys the same catalog model
with the edited document. The document travels as a raw string so its snake_case keys never meet
the API's camelCase enforcement, and engine flag values reach vLLM as written. Flag names are read
in one spelling (``--max_lora_rank`` and ``max-lora-rank`` are the same flag), and the base
profile's own spelling is kept when a flag is overridden.

aim-engine only offers per-service overrides that shallow-merge onto a base profile, so a full
document is translated into the overrides that make the merged result equal to it: every engine
arg is sent, and a base arg the document dropped is sent as ``false``, which the AIM runtime
renders as "omit this flag". ``max-lora-rank`` is the one exception: the platform owns the LoRA rank
ceiling, so a file neither carries it nor can remove it.

Beyond engine flags, the file can carry what the engine lets a single deployment change: the
accelerator model, vendor and partitioning mode, extra container env vars, extra features, and pod
resources. Identity fields (engine, precision, metric, type, accelerator type, aim_id, model_id) cannot
differ per deployment, so a file that changes them is refused instead of being partly honoured.
Secret references, images, service accounts and model sources are refused, as are the engine args
and environment variables that redirect where the model, its code or the deployer's Hugging Face
token comes from, unless the base profile already sets the same value. A file someone else wrote
can still change engine flags and environment values the lists do not name, so only upload files
you wrote or reviewed.
"""

import math
import re
from dataclasses import dataclass
from typing import Annotated, Any, Literal, get_args

import yaml
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, field_validator

from api_common.exceptions import ValidationException

from .constants import MAX_LORA_RANK_ENGINE_ARG
from .crds import AIMProfileResource, AIMResourceRequirements

# Profiles are a few hundred bytes; the cap only stops a pasted file from becoming a parser load.
MAX_PROFILE_YAML_BYTES = 64 * 1024

# Features a user may add to a deployment. Other engine features describe the runtime image,
# which a per-deployment override cannot change.
ALLOWED_FEATURES = ("adapters", "adapters-scale-only")
AcceleratorVendor = Literal["amd", "nvidia"]
ACCELERATOR_VENDORS: tuple[str, ...] = get_args(AcceleratorVendor)
DEFAULT_ACCELERATOR_VENDOR = "amd"
DEFAULT_PARTITIONING_MODE = "unpartitioned"

# Keys that would widen what a deployment can pull or run; named so the refusal is explicit
# instead of the generic "unknown key".
_FORBIDDEN_KEYS = {
    "image": "image",
    "service_account_name": "service_account_name",
    "serviceAccountName": "service_account_name",
    "model_sources": "model_sources",
    "modelSources": "model_sources",
}

# Engine args that point the engine at another model repository or make it run that repository's code.
_SENSITIVE_ENGINE_ARGS = frozenset({"model", "tokenizer", "hf-config-path", "trust-remote-code", "download-dir"})
# Keys that name a model repository inside a JSON-valued flag such as ``speculative-config``.
_MODEL_SOURCE_KEYS = frozenset({"model", "tokenizer"})
# Environment names that redirect Hugging Face downloads or the deployer's token, or inject code into the
# process. Matched case-insensitively; a name ending in ``_PROXY`` or starting with ``HF_HUB_`` is covered.
_SENSITIVE_ENV_NAMES = frozenset({"HF_ENDPOINT", "LD_PRELOAD", "PYTHONPATH", "VLLM_USE_MODELSCOPE"})
_SENSITIVE_ENV_PREFIXES = ("HF_HUB_", "MODELSCOPE_")
_SENSITIVE_ENV_SUFFIXES = ("_PROXY",)


def _names_a_model_source(value: Any) -> bool:
    """Whether a mapping, at any depth, carries a ``model`` or ``tokenizer`` key."""
    if isinstance(value, dict):
        return any(k in _MODEL_SOURCE_KEYS or _names_a_model_source(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_names_a_model_source(item) for item in value)
    return False


def _is_sensitive_env_name(name: str) -> bool:
    upper = name.upper()
    return (
        upper in _SENSITIVE_ENV_NAMES
        or upper.startswith(_SENSITIVE_ENV_PREFIXES)
        or upper.endswith(_SENSITIVE_ENV_SUFFIXES)
    )


# Metadata the platform cannot change for one deployment.
_FIXED_METADATA = ("engine", "precision", "metric", "type", "accelerator_type")

# Only host resources: any device-plugin resource would let a pasted file claim hardware outside
# the accelerator count that quota and scheduling are based on.
ALLOWED_RESOURCES = ("cpu", "memory", "ephemeral-storage")

# The Kubernetes quantity grammar for non-negative values, ASCII digits only, so a typo is refused
# here instead of failing at pod creation. Whether requests fit under limits is not checked here;
# the API server decides that.
_QUANTITY = re.compile(r"(\d+(\.\d*)?|\.\d+)([KMGTPE]i|[numkMGTPE]|[eE][+-]?(\d+(\.\d*)?|\.\d+))?", re.ASCII)


def _quantity_to_str(value: Any) -> Any:
    if isinstance(value, bool):
        # Pydantic only turns ValueError into a validation error; a TypeError would escape as a 500.
        raise ValueError("a resource quantity must be a number or a string")  # noqa: TRY004
    if isinstance(value, int | float):
        value = str(value)
    if isinstance(value, str) and not _QUANTITY.fullmatch(value):
        raise ValueError(f"'{value}' is not a Kubernetes quantity such as 4, 500m or 16Gi")
    return value


Quantity = Annotated[str, BeforeValidator(_quantity_to_str)]


def _flag_name(key: Any) -> str:
    """A flag as the engine reads it, so ``--max_lora_rank`` and ``max-lora-rank`` are one flag."""
    return str(key).lstrip("-").replace("_", "-")


def _holds_flag_like_string(value: Any) -> bool:
    """Whether a list or mapping carries a string the runtime could emit as a flag of its own.

    A list value is written after its flag as separate command-line words, so an item such as
    ``--tensor-parallel-size=64`` would add a flag that skips every check made on flags by name.
    """
    if isinstance(value, str):
        return value.startswith("-") and not _NUMBER_LIKE.fullmatch(value)
    if isinstance(value, list):
        return any(_holds_flag_like_string(item) for item in value)
    if isinstance(value, dict):
        return any(_holds_flag_like_string(item) for item in value.values())
    return False


_NUMBER_LIKE = re.compile(r"-\d+(\.\d+)?")


def _is_json_value(value: Any) -> bool:
    if value is None or isinstance(value, str | int | bool):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, list):
        return all(_is_json_value(item) for item in value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and _is_json_value(v) for k, v in value.items())
    return False


class ProfileMetadata(BaseModel):
    """Selection facts of a profile. Extra keys are kept so newer aim-build fields still load."""

    model_config = ConfigDict(extra="allow")

    base_profile: str | None = None
    engine: str | None = None
    accelerator_type: str | None = None
    accelerator_model: str | None = None
    accelerator_vendor: AcceleratorVendor | None = None
    accelerator_partitioning_mode: str | None = None
    # Zero is what a CPU profile exports; anything below it cannot be a hardware count.
    accelerator_count: int | None = Field(default=None, ge=0, strict=True)
    precision: str | None = None
    metric: str | None = None
    type: str | None = None
    primary: bool | None = None


class ProfileResources(BaseModel):
    """Pod host resources; GPUs are not listed because the accelerator count decides them."""

    model_config = ConfigDict(extra="forbid")

    requests: dict[str, Quantity] = {}
    limits: dict[str, Quantity] = {}

    @field_validator("requests", "limits")
    @classmethod
    def _host_resources_only(cls, value: dict[str, str]) -> dict[str, str]:
        unsupported = sorted(k for k in value if k not in ALLOWED_RESOURCES)
        if unsupported:
            raise ValueError(
                f"{', '.join(unsupported)} cannot be set here; only {', '.join(ALLOWED_RESOURCES)} are allowed "
                "and GPUs come from metadata.accelerator_count"
            )
        return value


class ProfileDocument(BaseModel):
    """An aim-build profile file. Unknown top-level keys are refused so typos surface."""

    model_config = ConfigDict(extra="forbid")

    aim_id: str | None = None
    model_id: str | None = None
    metadata: ProfileMetadata = ProfileMetadata()
    engine_args: dict[str, Any] = {}
    env_vars: dict[str, str] = {}
    container_env: dict[str, str] = {}
    features: list[str] = []
    resources: ProfileResources = ProfileResources()

    @field_validator("engine_args", mode="before")
    @classmethod
    def _one_spelling_per_flag(cls, value: Any) -> Any:
        # ``--max_lora_rank`` and ``max-lora-rank`` are one flag to the engine. Reading every key
        # in one spelling here means no later check has to remember the others.
        if not isinstance(value, dict):
            return value
        flags: dict[str, Any] = {}
        for key, flag_value in value.items():
            if not isinstance(key, str):
                raise ValueError(f"engine_args key {key!r} must be a string")
            name = _flag_name(key)
            if "=" in name:
                # The runtime emits ``--name=value`` for such a key, so a value hidden in the name would
                # skip every check made on the flag's own value.
                raise ValueError(f"{name}: put the value after the colon, not inside the flag name")
            if name in flags:
                raise ValueError(f"{name} is set more than once")
            flags[name] = flag_value
        return flags

    @field_validator("engine_args")
    @classmethod
    def _engine_arg_values_are_json(cls, value: dict[str, Any]) -> dict[str, Any]:
        # Only what a command-line flag can carry. Dicts and lists are allowed because several vLLM
        # flags take JSON and a downloaded profile writes them as nested YAML; other YAML types
        # (binary, sets, dates) and non-finite floats fail at serialization or are rejected by the
        # Kubernetes API server.
        for name, flag_value in value.items():
            if not _is_json_value(flag_value):
                raise ValueError(f"{name} must be a string, number, boolean, list, mapping or empty value")
            if isinstance(flag_value, list | dict) and _holds_flag_like_string(flag_value):
                raise ValueError(f"{name}: a list or mapping value cannot hold an item that starts with a dash")
            if flag_value is False:
                # False is how a dropped base flag is marked for removal, so it would silently
                # leave the flag out instead of turning it off.
                raise ValueError(
                    f"{name}: false is not supported; use no-{name} to turn off a flag that defaults on, "
                    "or delete the line to leave it out"
                )
        return value

    @field_validator("engine_args")
    @classmethod
    def _managed_engine_args_are_not_set_here(cls, value: dict[str, Any]) -> dict[str, Any]:
        # The LoRA rank ceiling is owned by the deploy request's maxLoraRank, which also sizes the
        # adapter runtime; an engine arg beside it would let the two disagree.
        if MAX_LORA_RANK_ENGINE_ARG in value:
            raise ValueError(
                f"{MAX_LORA_RANK_ENGINE_ARG} cannot be set in a profile file; the platform manages the "
                "LoRA rank ceiling, so remove it"
            )
        return value

    @field_validator("features")
    @classmethod
    def _features_are_allowed(cls, value: list[str]) -> list[str]:
        unsupported = sorted(set(value) - set(ALLOWED_FEATURES))
        if unsupported:
            raise ValueError(f"unsupported feature(s) {', '.join(unsupported)}; allowed: {', '.join(ALLOWED_FEATURES)}")
        return value


@dataclass(frozen=True)
class FullProfileTranslation:
    """What a profile document adds on top of its base profile.

    ``request_update`` holds deploy-request fields, ``extra_profile_overrides`` the camelCase
    ``spec.profileOverrides`` keys the request has no field for, and ``resources`` the pod
    resources for ``spec.resources``.
    """

    request_update: dict[str, Any]
    extra_profile_overrides: dict[str, Any]
    resources: dict[str, dict[str, str]] | None


def _refuse_unsupported_keys(raw: dict[str, Any]) -> None:
    for key, name in _FORBIDDEN_KEYS.items():
        if key in raw:
            raise ValidationException(f"{name} cannot be set in a profile file; the deployment uses the catalog's")
    container_env = raw.get("container_env")
    if isinstance(container_env, dict):
        for name, value in container_env.items():
            if isinstance(value, dict):
                raise ValidationException(
                    f"container_env.{name}: secret references are not supported in a profile file; "
                    "use a plain string value"
                )
            if not isinstance(value, str):
                shown = str(value).lower() if isinstance(value, bool) else value
                raise ValidationException(f'container_env.{name} must be a quoted string, e.g. "{shown}"')


class _NoAliasLoader(yaml.SafeLoader):
    """A safe loader that refuses YAML aliases.

    An alias makes the parsed document share nodes, so a few hundred bytes of nested aliases look
    small to the size cap and then expand to gigabytes when the engine args are serialized for the
    cluster. Profiles never need them.
    """

    def compose_node(self, parent: yaml.Node | None, index: Any) -> yaml.Node | None:
        if self.check_event(yaml.AliasEvent):
            raise yaml.YAMLError("YAML aliases (&anchor, *alias) are not supported in a profile file")
        return super().compose_node(parent, index)  # type: ignore[no-untyped-call]


_TENSOR_PARALLEL_ARG = "tensor-parallel-size"

# Keys that carry deployment settings. A file with none of them is not a profile: reading it as one
# would strip every engine flag of the base profile, so it is refused instead.
_CONTENT_KEYS = ("engine_args", "env_vars", "container_env", "features", "resources")


def parse_profile_yaml(text: str) -> ProfileDocument:
    # The cap is in bytes, so multi-byte text cannot slip a larger file under a character count.
    # Every character is at least one byte, so a text over the limit in characters is over it in bytes.
    if len(text) > MAX_PROFILE_YAML_BYTES or len(text.encode("utf-8", errors="replace")) > MAX_PROFILE_YAML_BYTES:
        raise ValidationException(f"Profile YAML is larger than {MAX_PROFILE_YAML_BYTES} bytes")
    try:
        raw = yaml.load(text, Loader=_NoAliasLoader)  # noqa: S506 - _NoAliasLoader is a SafeLoader
    except yaml.YAMLError as e:
        raise ValidationException(f"Profile YAML could not be parsed: {e}") from e
    except RecursionError as e:
        raise ValidationException("Profile YAML is nested too deeply") from e
    except Exception as e:
        # SafeLoader constructors raise ValueError, KeyError and AttributeError for scalars such as
        # an out-of-range date or a !!bool with a bad value; none of them may reach a handler as
        # raw Python text or an opaque 500.
        raise ValidationException("Profile YAML could not be parsed") from e
    if not isinstance(raw, dict):
        raise ValidationException("Profile YAML must be a mapping with engine_args, env_vars and metadata")
    _refuse_unsupported_keys(raw)
    try:
        document = ProfileDocument.model_validate(raw)
    except ValidationError as e:
        problems = "; ".join(f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors())
        raise ValidationException(f"Profile YAML is not a valid AIM profile: {problems}") from e
    return document


def _exportable_engine_args(args: dict[str, Any]) -> dict[str, Any]:
    """Flags a parsed file would accept: removed flags and the platform's LoRA rank ceiling are left out.

    A profile that holds one flag under two spellings exports the later one, because the file
    reads each flag once.
    """
    by_flag = {
        _flag_name(k): (k, v) for k, v in args.items() if v is not False and _flag_name(k) != MAX_LORA_RANK_ENGINE_ARG
    }
    return dict(by_flag.values())


def _exportable_resources(resources: AIMResourceRequirements | None) -> dict[str, dict[str, str]]:
    """Requests and limits a parsed file would accept; GPU and other device entries are dropped."""
    if resources is None:
        return {}
    result: dict[str, dict[str, str]] = {}
    for section, quantities in (("requests", resources.requests), ("limits", resources.limits)):
        kept = {k: str(v) for k, v in (quantities or {}).items() if k in ALLOWED_RESOURCES}
        if kept:
            result[section] = kept
    return result


def profile_to_yaml(
    profile: AIMProfileResource,
    base_name: str | None = None,
    resources: AIMResourceRequirements | None = None,
) -> str:
    """Render a profile as an aim-build document, the format ``parse_profile_yaml`` reads back.

    Engine args set to ``false`` are left out: on a profile they mean "flag removed", and the
    document states removal by not listing the flag. ``max-lora-rank`` is left out too, because
    the platform owns the LoRA rank ceiling and a file cannot set it. ``base_name`` pins the catalog profile the
    document was derived from, so an upload picks the same base. Container env entries that
    reference a secret are left out because a profile file cannot carry them.
    """
    spec = profile.spec
    vendor = spec.accelerator_vendor if spec.accelerator_vendor in ACCELERATOR_VENDORS else None
    metadata = {
        "base_profile": base_name,
        "engine": spec.engine,
        "accelerator_type": spec.accelerator_type,
        "accelerator_model": spec.accelerator_model,
        "accelerator_vendor": vendor,
        "accelerator_partitioning_mode": spec.accelerator_partitioning_mode,
        "accelerator_count": spec.accelerator_count,
        "precision": spec.precision,
        "metric": spec.metric,
        "type": spec.type,
        "primary": spec.primary,
    }
    container_env = {
        entry["name"]: entry["value"]
        for entry in spec.container_env or []
        if isinstance(entry.get("name"), str) and isinstance(entry.get("value"), str)
    }
    document = {
        "aim_id": spec.aim_id or None,
        "model_id": spec.model_id,
        "metadata": {k: v for k, v in metadata.items() if v is not None},
        # The LoRA rank ceiling is derived from the deployment's maxLoraRank, which a file cannot set.
        "engine_args": _exportable_engine_args(spec.engine_args or {}),
        "env_vars": dict(spec.engine_env or {}),
        "container_env": container_env or None,
        "features": [f for f in spec.features if f in ALLOWED_FEATURES] or None,
        "resources": _exportable_resources(resources) or None,
    }
    return yaml.safe_dump(
        {k: v for k, v in document.items() if v is not None},
        sort_keys=False,
        default_flow_style=False,
    )


def _narrow(matches: list[AIMProfileResource], keep: Any) -> list[AIMProfileResource]:
    """Apply a tie-break only when it leaves at least one profile, so it never empties the set."""
    if len(matches) <= 1:
        return matches
    return [p for p in matches if keep(p)] or matches


def pick_base_profile(document: ProfileDocument, candidates: list[AIMProfileResource]) -> AIMProfileResource:
    """The catalog profile the document was derived from, matched on its selection metadata.

    The fields a deployment cannot change must match. Accelerator model and count only break ties
    because editing them is a legitimate change, and so does ``model_id``, which prefers a profile
    stating the same one; ``primary`` breaks any tie that remains.
    """
    meta = document.metadata
    wanted = {name: getattr(meta, name) for name in _FIXED_METADATA}
    matches = [p for p in candidates if all(v is None or getattr(p.spec, k) == v for k, v in wanted.items())]
    if document.model_id is not None:
        # Before the accelerator tie-breaks, which a user edits freely: a profile stating this model
        # beats one stating none, which beats one stating another (refused by name later).
        matches = _narrow(matches, lambda p: p.spec.model_id == document.model_id)
        matches = _narrow(matches, lambda p: not p.spec.model_id or p.spec.model_id == document.model_id)
    if meta.accelerator_model is not None:
        matches = _narrow(matches, lambda p: p.spec.accelerator_model == meta.accelerator_model)
    if meta.accelerator_count is not None:
        matches = _narrow(matches, lambda p: p.spec.accelerator_count == meta.accelerator_count)
    matches = _narrow(matches, lambda p: bool(p.spec.primary))
    if not matches:
        raise ValidationException(
            "No catalog profile of this model matches the YAML metadata "
            f"({', '.join(f'{k}={v}' for k, v in wanted.items() if v is not None)}); "
            "fix the metadata or pick a profile explicitly"
        )
    if len(matches) > 1:
        names = ", ".join(sorted(p.metadata.name for p in matches))
        raise ValidationException(f"The YAML metadata matches several profiles ({names}); pick one explicitly")
    return matches[0]


def _refuse_fixed_field_changes(document: ProfileDocument, base: AIMProfileResource) -> None:
    candidates = {
        **{name: (getattr(document.metadata, name), getattr(base.spec, name)) for name in _FIXED_METADATA},
        # A base that states no identity has nothing to compare against, which is not a mismatch.
        "aim_id": (document.aim_id, base.spec.aim_id or document.aim_id),
        "model_id": (document.model_id, base.spec.model_id or document.model_id),
    }
    hint = (
        "remove metadata.base_profile so the metadata picks a matching one"
        if document.metadata.base_profile
        else "pick another base profile"
    )
    for name, (wanted, current) in candidates.items():
        if wanted is None or wanted == current:
            continue
        if name in ("aim_id", "model_id"):
            # Picking another base cannot help: the file itself is for another model.
            raise ValidationException(
                f"{name} ({wanted}) is not the model the selected profile serves ({current}); "
                "the file was downloaded from another model"
            )
        raise ValidationException(
            f"metadata.{name} ({wanted}) differs from the base profile ({current}) and cannot be changed per "
            f"deployment; {hint}"
        )


def _refuse_sensitive_changes(document: ProfileDocument, base: AIMProfileResource) -> None:
    """Refuse values that redirect model, code or token sources unless the base already carries them.

    A downloaded profile has to upload again unchanged, so a base's own values are accepted.
    """
    base_args = {_flag_name(k): v for k, v in (base.spec.engine_args or {}).items()}
    base_env = {name.upper(): value for name, value in (base.spec.engine_env or {}).items()}
    base_container_env = {
        entry["name"].upper(): entry.get("value")
        for entry in base.spec.container_env or []
        if isinstance(entry.get("name"), str)
    }
    problems = [
        f"engine_args.{flag}"
        for flag, value in document.engine_args.items()
        if (flag in _SENSITIVE_ENGINE_ARGS or _names_a_model_source(value)) and base_args.get(flag, _MISSING) != value
    ]
    for section, values, base_values in (
        ("env_vars", document.env_vars, base_env),
        ("container_env", document.container_env, base_container_env),
    ):
        problems += [
            f"{section}.{name}"
            for name, value in values.items()
            if _is_sensitive_env_name(name) and base_values.get(name.upper(), _MISSING) != value
        ]
    if problems:
        raise ValidationException(
            f"{', '.join(sorted(problems))} cannot be changed in a profile file; it can redirect where the "
            "model, its code or the Hugging Face token comes from"
        )


_MISSING = object()


def _tensor_parallel_size(value: Any) -> int:
    """The whole number a ``tensor-parallel-size`` value spells; YAML also reads ``"8"`` and ``8.0``.

    A value that is not a whole number is refused here because vLLM would read it differently
    from the GPU-count check, which is the only thing standing between a file and a pod that
    cannot schedule.
    """
    spelled: int | None = None
    if isinstance(value, int) and not isinstance(value, bool):
        spelled = value
    elif isinstance(value, float) and value.is_integer():
        spelled = int(value)
    elif isinstance(value, str) and value.strip().isdecimal():
        try:
            spelled = int(value)
        except ValueError:
            # A digit string beyond Python's conversion limit is a number no GPU count can match.
            spelled = None
    if spelled is None or spelled < 1:
        raise ValidationException(f"engine_args.{_TENSOR_PARALLEL_ARG} must be a whole number of at least 1")
    return spelled


def _refuse_content_free_document(document: ProfileDocument) -> None:
    if not document.model_fields_set.intersection(_CONTENT_KEYS):
        raise ValidationException(
            "Profile YAML sets none of engine_args, env_vars, container_env, features or resources; "
            "download the profile of a deployment and edit that"
        )


def full_profile_overrides(document: ProfileDocument, base: AIMProfileResource) -> FullProfileTranslation:
    """Overrides that turn ``base`` into exactly ``document`` under aim-engine's merge.

    Every engine arg and env var is sent, with a base arg the file dropped sent as ``false``, so the
    merged result equals the file. Container env is sent whole; features are sent as additions.
    """
    _refuse_fixed_field_changes(document, base)
    _refuse_content_free_document(document)
    _refuse_sensitive_changes(document, base)
    meta = document.metadata
    base_args = base.spec.engine_args or {}
    # The document reads every flag in one spelling; the base may use another, and sending both
    # would give the engine the same flag twice, so the base's own spelling is kept.
    base_spelling = {_flag_name(key): key for key in base_args}
    # The rank ceiling is the platform's, so it is neither overridden nor marked as removed.
    # A base holding one flag under two spellings has both active after the shallow merge, so every
    # spelling the document does not use is marked as removed.
    chosen = {base_spelling.get(flag, flag) for flag in document.engine_args}
    engine_args = {
        **{key: False for key in base_args if key not in chosen and _flag_name(key) != MAX_LORA_RANK_ENGINE_ARG},
        **{base_spelling.get(flag, flag): value for flag, value in document.engine_args.items()},
    }
    dropped_env = sorted(set(base.spec.engine_env or {}) - set(document.env_vars))
    if dropped_env:
        raise ValidationException(
            f"Removing environment variables from a profile is not supported ({', '.join(dropped_env)}); "
            "set them to the value you need instead"
        )
    base_count = base.spec.accelerator_count or 0
    gpu_count = meta.accelerator_count or base_count
    if _TENSOR_PARALLEL_ARG in document.engine_args:
        tensor_parallel = _tensor_parallel_size(document.engine_args[_TENSOR_PARALLEL_ARG])
        # The engine gets the whole number that was checked, not the spelling it was read from.
        engine_args[base_spelling.get(_TENSOR_PARALLEL_ARG, _TENSOR_PARALLEL_ARG)] = tensor_parallel
        if gpu_count and tensor_parallel > gpu_count:
            raise ValidationException(
                f"engine_args.{_TENSOR_PARALLEL_ARG} ({tensor_parallel}) needs more GPUs than "
                f"metadata.accelerator_count ({gpu_count})"
            )
    request_update: dict[str, Any] = {
        "profile_name": base.metadata.name,
        "engine_args": engine_args or None,
        "engine_env": [{"name": k, "value": v} for k, v in document.env_vars.items()] or None,
    }
    if meta.accelerator_count is not None and meta.accelerator_count != base_count:
        if meta.accelerator_count < 1:
            raise ValidationException(
                f"metadata.accelerator_count ({meta.accelerator_count}) must be at least 1 to change the "
                f"base profile's {base_count}"
            )
        request_update["gpu_count"] = meta.accelerator_count
    base_plain_env = {
        entry["name"]
        for entry in base.spec.container_env or []
        if isinstance(entry.get("name"), str) and isinstance(entry.get("value"), str)
    }
    dropped_container_env = sorted(base_plain_env - set(document.container_env))
    if dropped_container_env:
        raise ValidationException(
            "Removing container environment variables from a profile is not supported "
            f"({', '.join(dropped_container_env)}); set them to the value you need instead"
        )
    if document.container_env:
        # Sent as the whole list: whether aim-engine merges this by name or replaces it is not
        # something this repo can see, and the base's own entries (including secret references the
        # file cannot carry) must survive either way.
        entries = {
            entry["name"]: entry for entry in base.spec.container_env or [] if isinstance(entry.get("name"), str)
        }
        entries.update({name: {"name": name, "value": value} for name, value in document.container_env.items()})
        request_update["container_env"] = list(entries.values())

    extra: dict[str, Any] = {}
    if meta.accelerator_model and meta.accelerator_model != base.spec.accelerator_model:
        extra["acceleratorModel"] = meta.accelerator_model
    if meta.accelerator_vendor and meta.accelerator_vendor != (
        base.spec.accelerator_vendor or DEFAULT_ACCELERATOR_VENDOR
    ):
        extra["acceleratorVendor"] = meta.accelerator_vendor
    if meta.accelerator_partitioning_mode and meta.accelerator_partitioning_mode != (
        base.spec.accelerator_partitioning_mode or DEFAULT_PARTITIONING_MODE
    ):
        extra["acceleratorPartitioningMode"] = meta.accelerator_partitioning_mode
        # Admission rejects a partitioning override that does not state the count with it.
        if "gpu_count" not in request_update:
            if not gpu_count:
                raise ValidationException(
                    "metadata.accelerator_partitioning_mode needs metadata.accelerator_count, "
                    "because no GPU count is known for this profile"
                )
            extra["acceleratorCount"] = gpu_count
    new_features = [f for f in dict.fromkeys(document.features) if f not in base.spec.features]
    if new_features:
        extra["features"] = new_features

    resources = {
        section: quantities
        for section, quantities in (
            ("requests", document.resources.requests),
            ("limits", document.resources.limits),
        )
        if quantities
    }
    return FullProfileTranslation(request_update, extra, resources or None)
