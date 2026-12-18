# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""FastAPI exception handlers specific to the AIWB API (Kubernetes client, etc.)."""

from http import HTTPStatus

from fastapi import Request
from fastapi.responses import JSONResponse
from kubernetes.client.exceptions import ApiException
from loguru import logger

from api_common.schemas import ErrorResponse

from .artifacts.service import EXPORT_RETRY_AFTER_SECONDS, ExportBusyException


def api_exception_handler(request: Request, exc: ApiException) -> JSONResponse:
    """
    Handler for Kubernetes ApiException.
    Maps Kubernetes API errors to appropriate HTTP status codes.
    """
    status_code = exc.status if hasattr(exc, "status") else HTTPStatus.INTERNAL_SERVER_ERROR

    if status_code == 404:
        logger.debug(f"Kubernetes resource not found in request {request.url}: {exc.reason}")
    elif status_code < 500:
        logger.warning(f"Kubernetes API client error in request {request.url}: {exc.reason}")
    else:
        logger.error(f"Kubernetes API server error in request {request.url}: {exc.reason}")

    body = getattr(exc, "body", None)
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")

    return JSONResponse(
        status_code=status_code,
        content=ErrorResponse(
            detail=f"Kubernetes API error: {exc.reason}",
            additional_info=body,
        ).model_dump(by_alias=True, exclude_none=True),
    )


def export_busy_exception_handler(request: Request, exc: ExportBusyException) -> JSONResponse:
    """
    Handler for ExportBusyException.
    Maps to 429 Too Many Requests, with a Retry-After hint for when a slot is likely to be free.
    """
    logger.debug(f"Export refused as the server is busy in request {request.url}: {str(exc)}")
    return JSONResponse(
        status_code=HTTPStatus.TOO_MANY_REQUESTS,
        headers={"Retry-After": str(EXPORT_RETRY_AFTER_SECONDS)},
        content=ErrorResponse(detail=exc.message, additional_info=exc.detail).model_dump(
            by_alias=True, exclude_none=True
        ),
    )
