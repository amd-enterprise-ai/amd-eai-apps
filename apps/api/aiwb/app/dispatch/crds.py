# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Generic Kubernetes API response models."""

from datetime import datetime
from typing import Any

from pydantic import Field

from api_common.schemas import BaseModel


class K8sMetadata(BaseModel):
    name: str
    namespace: str | None = None
    uid: str | None = None
    generation: int | None = Field(
        None,
        description=(
            "Version of the object's spec: increases each time the spec is edited, and not when its status is updated."
        ),
    )
    # Internal: the precondition token for a write. Excluded so it never reaches clients, whose
    # version token is ``generation``.
    resource_version: str | None = Field(None, exclude=True)
    labels: dict[str, str] = Field(default_factory=dict)
    annotations: dict[str, str] = Field(default_factory=dict)
    creation_timestamp: datetime | None = None
    owner_references: list[dict[str, Any]] = Field(default_factory=list)


class K8sListResponse(BaseModel):
    api_version: str
    kind: str
    items: list[dict[str, Any]]
    metadata: dict[str, Any] = Field(default_factory=dict)
