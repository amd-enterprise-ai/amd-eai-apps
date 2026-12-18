# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

from pydantic import ConfigDict, Field

from api_common.schemas import BaseModel

from ..dispatch.crds import K8sMetadata


class AnchorMetadata(K8sMetadata):
    model_config = ConfigDict(extra="allow")
    uid: str


class BlueprintAnchor(BaseModel):
    model_config = ConfigDict(extra="allow")
    metadata: AnchorMetadata


class DeploymentSpec(BaseModel):
    model_config = ConfigDict(extra="allow")
    replicas: int = 1


class DeploymentStatus(BaseModel):
    model_config = ConfigDict(extra="allow")
    available_replicas: int | None = 0


class BlueprintWorkload(BaseModel):
    model_config = ConfigDict(extra="allow")
    metadata: K8sMetadata
    spec: DeploymentSpec = Field(default_factory=DeploymentSpec)
    status: DeploymentStatus = Field(default_factory=DeploymentStatus)
