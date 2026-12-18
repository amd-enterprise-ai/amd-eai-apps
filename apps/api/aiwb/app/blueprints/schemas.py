# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

from enum import StrEnum
from uuid import UUID

from api_common.schemas import BaseModel


class BlueprintPlatform(StrEnum):
    """Hardware platform supported by a blueprint."""

    INSTINCT = "instinct"
    RADEON = "radeon"


class BlueprintChart(BaseModel):
    """Pinned OCI chart backing a blueprint."""

    repository: str
    version: str


class BlueprintResponse(BaseModel):
    """Curated blueprint catalog entry."""

    id: str
    name: str
    description: str
    chart: BlueprintChart
    docs_url: str
    platforms: list[BlueprintPlatform]


class BlueprintDeployRequest(BaseModel):
    """Requested hardware platform for a deployment."""

    platform: BlueprintPlatform


class BlueprintDeploymentStatus(StrEnum):
    """Deployment state derived from owned Kubernetes Deployments."""

    PENDING = "pending"
    READY = "ready"


class BlueprintDeploymentResponse(BaseModel):
    """Accepted blueprint deployment."""

    id: UUID
    blueprint_id: str
    project: str
    platform: BlueprintPlatform
    status: BlueprintDeploymentStatus
    access_url: str | None = None
