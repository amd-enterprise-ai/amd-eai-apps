# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

from uuid import uuid4

import pytest
from pydantic import ValidationError

from api_common.secrets import SecretUseCase
from app.secrets.enums import SecretKind, SecretScope
from app.secrets.schemas import OrganizationSecretIn, ProjectSecretIn


def test_organization_secret_rejects_kubernetes_secret_type() -> None:
    with pytest.raises(ValidationError, match="not allowed for organization-scoped secrets"):
        OrganizationSecretIn(
            name="org-secret",
            manifest="apiVersion: external-secrets.io/v1beta1\nkind: ExternalSecret",
            type=SecretKind.KUBERNETES_SECRET,
            scope=SecretScope.ORGANIZATION,
            project_ids=[uuid4()],
        )


def test_organization_secret_requires_organization_scope() -> None:
    with pytest.raises(ValidationError, match="Scope must be Organization"):
        OrganizationSecretIn(
            name="org-secret",
            manifest="apiVersion: external-secrets.io/v1beta1\nkind: ExternalSecret",
            type=SecretKind.EXTERNAL_SECRET,
            scope=SecretScope.PROJECT,
            project_ids=[uuid4()],
        )


def test_project_secret_rejects_s3_use_case() -> None:
    with pytest.raises(ValidationError, match="S3 use case is not allowed"):
        ProjectSecretIn(
            name="project-secret",
            manifest="apiVersion: v1\nkind: Secret",
            type=SecretKind.KUBERNETES_SECRET,
            scope=SecretScope.PROJECT,
            use_case=SecretUseCase.S3,
        )


def test_project_secret_requires_project_scope() -> None:
    with pytest.raises(ValidationError, match="Scope must be Project"):
        ProjectSecretIn(
            name="project-secret",
            manifest="apiVersion: v1\nkind: Secret",
            type=SecretKind.KUBERNETES_SECRET,
            scope=SecretScope.ORGANIZATION,
        )
