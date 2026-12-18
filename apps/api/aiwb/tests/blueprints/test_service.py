# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import json

import pytest

from api_common.exceptions import NotFoundException, ValidationException
from app.blueprints.schemas import BlueprintChart, BlueprintPlatform, BlueprintResponse
from app.blueprints.service import (
    CATALOG_PATH,
    ensure_platform_supported,
    get_blueprint,
    list_blueprints,
    require_blueprint,
)


def test_catalog_entries_are_unique_and_valid() -> None:
    blueprints = list_blueprints()
    ids = [blueprint.id for blueprint in blueprints]

    assert len(blueprints) == len(json.loads(CATALOG_PATH.read_text(encoding="utf-8")))
    assert len(ids) == len(set(ids))
    for blueprint in blueprints:
        assert blueprint.name
        assert blueprint.description
        assert blueprint.chart.repository.startswith("oci://")
        assert blueprint.chart.version
        assert blueprint.docs_url.startswith("https://")
        assert blueprint.platforms


def test_catalog_excludes_blueprints_the_deployer_cannot_install() -> None:
    assert get_blueprint("med-assist") is None
    assert get_blueprint("telecom-assistant") is None


def test_get_blueprint_returns_catalog_entry() -> None:
    blueprint = get_blueprint("agentic-rag")

    assert blueprint is not None
    assert blueprint.chart.repository.endswith("/aimsb-agentic-rag")


def test_get_blueprint_returns_none_for_unknown_id() -> None:
    assert get_blueprint("unknown-blueprint") is None


def test_get_blueprint_needs_the_whole_id() -> None:
    assert get_blueprint("agentic") is None
    assert get_blueprint("agentic-rag-extra") is None


def test_require_blueprint_returns_catalog_entry() -> None:
    assert require_blueprint("agentic-rag").id == "agentic-rag"


def test_require_blueprint_rejects_unknown_id() -> None:
    with pytest.raises(NotFoundException, match="Blueprint not found"):
        require_blueprint("unknown-blueprint")


def test_every_listed_platform_is_accepted_and_others_are_refused() -> None:
    blueprint = BlueprintResponse(
        id="instinct-only",
        name="Instinct only",
        description="Test blueprint",
        chart=BlueprintChart(repository="oci://example.com/charts/instinct-only", version="1.0.0"),
        docs_url="https://example.com/docs",
        platforms=[BlueprintPlatform.INSTINCT],
    )

    ensure_platform_supported(blueprint, BlueprintPlatform.INSTINCT)
    with pytest.raises(ValidationException, match="does not support") as raised:
        ensure_platform_supported(blueprint, BlueprintPlatform.RADEON)

    assert raised.value.detail == "Blueprint 'instinct-only' supports: instinct."
