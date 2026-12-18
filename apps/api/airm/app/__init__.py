# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import asyncio
import math
import os
import sys
from asyncio import Task
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import APIRouter, Depends, FastAPI
from fastapi_mcp import FastApiMCP
from loguru import logger
from sqlalchemy.exc import IntegrityError

from api_common.database import dispose_db, init_db
from api_common.exceptions import (
    BaseApiException,
    ConflictException,
    ExternalServiceError,
    ForbiddenException,
    InconsistentStateException,
    NotFoundException,
    PreconditionNotMetException,
    UnhealthyException,
    UploadFailedException,
    ValidationException,
)
from api_common.fastapi import (
    base_api_exception_handler,
    conflict_exception_handler,
    exception_group_handler,
    external_service_error_handler,
    forbidden_exception_handler,
    generic_exception_handler,
    inconsistent_state_exception_handler,
    integrity_error_handler,
    not_found_exception_handler,
    precondition_not_met_exception_handler,
    unhealthy_exception_handler,
    upload_failed_exception_handler,
    validation_exception_handler,
    value_error_handler,
)
from api_common.health.router import router as health_router
from api_common.middleware import CamelCaseMiddleware

from .clusters.router import router as clusters_router
from .messaging.admin import configure_inbound_vhost
from .messaging.consumer import start_consuming_from_common_feedback_queue
from .messaging.queues import configure_queues_for_common_vhost
from .metrics.service import init_prometheus_client
from .organizations.router import router as organizations_router
from .projects.router import router as projects_router
from .secrets.router import router as secrets_router
from .storages.router import router as storages_router
from .users.router import router as users_router
from .utilities.keycloak_admin import init_keycloak_admin_client
from .utilities.prometheus_instrumentation import setup_instrumentation, start_metrics_server
from .utilities.security import create_logged_in_user_in_system, track_user_activity_from_token
from .workloads.router import router as workloads_router

load_dotenv(override=False)

consumer_task: Task | None = None

# Keycloak and the RabbitMQ management API (15672) are the only startup dependencies with
# no init-container gate: the chart waits on Postgres and on RabbitMQ's AMQP port, so the
# process can reach startup while those two are still coming up. Any exception below exits
# the process, and the kubelet then restarts a container that would have been healthy a few
# seconds later. With replicas=1 that restart is a total API outage, which is what E2E sees
# as a failed fetch, so a blip is retried in-process instead.


def _startup_seconds(name: str, default: str) -> float:
    """Read a startup timing value, rejecting anything that cannot bound a deadline.

    `float()` happily returns `inf` and `nan`. Either one makes `remaining <= 0` false
    forever, so the retry loop never reaches its deadline branch and startup hangs well
    past the probe window -- the failure this retry exists to prevent, reintroduced by a
    typo in an env var. A non-positive budget is rejected too: it disables the retry
    silently, which is a surprise rather than a configuration.

    Raised at import so a misconfigured pod dies immediately with the offending name, which
    an operator can read, instead of hanging until the kubelet kills it.
    """
    raw = os.environ.get(name, default)
    try:
        value = float(raw)
    except ValueError:
        # `float()`'s own message quotes the text but never the variable, so an operator
        # reading a crash loop learns that "90s" is not a float without learning which of
        # the timing settings they typed it into.
        raise ValueError(f"{name} must be a positive, finite number of seconds, got {raw!r}") from None
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive, finite number of seconds, got {value!r}")
    return value


# The retry budget is a single wall-clock deadline shared by every retried step, not a
# per-step attempt count: a per-step budget multiplies by the number of steps, and an
# attempt against a dependency that accepts the connection and never answers is unbounded
# on its own. STARTUP_RETRY_MAX_SECONDS must stay strictly below the chart's startupProbe
# window, or the kubelet kills the container mid-retry and the retry achieves nothing. The
# chart derives that window from the same value it sets here, so the two move together;
# this default applies only outside the chart.
STARTUP_RETRY_MAX_SECONDS = _startup_seconds("STARTUP_RETRY_MAX_SECONDS", "90")
STARTUP_RETRY_ATTEMPT_TIMEOUT_SECONDS = _startup_seconds("STARTUP_RETRY_ATTEMPT_TIMEOUT_SECONDS", "15")
STARTUP_RETRY_INITIAL_BACKOFF_SECONDS = 1.0
STARTUP_RETRY_MAX_BACKOFF_SECONDS = 8.0


async def retry_startup_dependency[T](description: str, step: Callable[[], Awaitable[T]], deadline: float) -> T:
    """Await an ungated external dependency, retrying transient failures until `deadline`.

    `deadline` is an event-loop clock reading shared across the whole startup sequence, so
    the total time spent retrying is bounded no matter how many steps retry. Each attempt
    is itself bounded, because a hung connection would otherwise consume the budget in one
    attempt.

    The *most recent* attempt's failure reaches the caller as the `__cause__` of the
    deadline error, including when that attempt hangs rather than failing fast: both the
    fail-fast and the hung-attempt paths leave through the single raise at the top of the
    loop, so neither loses the descriptive message or the dependency's own error.

    Read `__cause__` precisely: it is the last attempt's failure, not the most
    *informative* one. If an earlier attempt failed with, say, an authentication error and
    the final attempt merely timed out, `__cause__` is that bare attempt timeout and the
    useful error is not in the chain -- it is in the per-attempt `logger.warning` above,
    which records every failure with `{!r}`. No heuristic picks a "better" cause on
    purpose: ranking exception types would be guesswork, and a wrong guess hides the
    genuinely current failure behind a stale one. Read the whole startup log, not just the
    final traceback.

    Retrying does not distinguish transient from permanent: a `TypeError` from a config or
    code bug is retried for the full budget, turning a fast crash-loop into a slow one.
    That is deliberate -- classifying transience across Keycloak, httpx and aio_pika is not
    reliable -- and the cost is bounded by the same deadline as everything else.
    """
    loop = asyncio.get_running_loop()
    backoff = STARTUP_RETRY_INITIAL_BACKOFF_SECONDS
    attempt = 0
    last_error: BaseException | None = None

    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            if attempt == 0:
                # Never contacted: an earlier step spent the shared budget. Saying this
                # dependency "was not ready" would blame a host nobody has spoken to, and
                # sends whoever reads the startup log after the wrong component.
                raise TimeoutError(
                    f"{description} was never attempted: the startup retry budget was already spent "
                    f"by an earlier dependency"
                )
            raise TimeoutError(
                f"{description} was not ready within the startup retry budget after {attempt} attempts"
            ) from last_error

        attempt += 1
        try:
            async with asyncio.timeout(min(STARTUP_RETRY_ATTEMPT_TIMEOUT_SECONDS, remaining)):
                return await step()
        except Exception as error:
            last_error = error
            sleep_for = min(backoff, deadline - loop.time())
            if sleep_for <= 0:
                # Budget gone. Fall through to the loop head so the descriptive, chained
                # error is raised from one place. `backoff` is always positive, so
                # `sleep_for <= 0` implies `remaining <= 0` there: this cannot spin.
                continue
            logger.warning(
                "{} not ready on attempt {}, retrying in {:.1f}s: {!r}", description, attempt, sleep_for, error
            )
            await asyncio.sleep(sleep_for)
            backoff = min(backoff * 2, STARTUP_RETRY_MAX_BACKOFF_SECONDS)


@asynccontextmanager
async def lifespan(app_lifespan: FastAPI) -> AsyncIterator[None]:
    await startup_event(app_lifespan)
    yield
    await shutdown_event(app_lifespan)


async def startup_event(app_lifespan: FastAPI) -> None:
    global consumer_task
    app_state = app_lifespan.state

    # Set logging level
    logger.remove()
    logger.add(sys.stderr, level="INFO")

    # One budget for the whole sequence, taken before the first dependency is touched.
    retry_deadline = asyncio.get_running_loop().time() + STARTUP_RETRY_MAX_SECONDS

    try:
        init_db()
    except Exception as e:
        logger.exception("Failed to connect to database", e)
        sys.exit(1)

    try:
        # Initialize Keycloak Admin Client and store in app.state
        app_state.keycloak_admin_client = await retry_startup_dependency(
            "Keycloak admin client", init_keycloak_admin_client, retry_deadline
        )
    except Exception as e:
        logger.exception("Failed to initialize Keycloak admin client", e)
        sys.exit(1)

    try:
        # Initialize Prometheus Client and store in app.state
        app_state.prometheus_client = init_prometheus_client()
    except Exception as e:
        logger.exception("Failed to initialize Prometheus client", e)

    try:
        # Start listening inbound queue from the agents.
        await retry_startup_dependency("RabbitMQ management API", configure_inbound_vhost, retry_deadline)
        await retry_startup_dependency(
            "RabbitMQ common vhost queues", configure_queues_for_common_vhost, retry_deadline
        )
        consumer_task = start_consuming_from_common_feedback_queue(app_state=app_state)
    except Exception as e:
        logger.exception("Failed to start listening inbound queue", e)
        sys.exit(1)

    try:
        start_metrics_server()
    except Exception as e:
        logger.exception("Failed to expose metrics", e)
        sys.exit(1)


async def shutdown_event(app_lifespan: FastAPI) -> None:
    global consumer_task
    if consumer_task:
        consumer_task.cancel()
        try:
            await consumer_task  # Wait for the task to actually cancel
        except asyncio.CancelledError:
            logger.info("Message consumer task cancelled successfully.")
        except Exception as e:
            logger.error(f"Error during consumer task shutdown: {e}")

    await dispose_db()


app = FastAPI(
    name="AMD Resource Manager API",
    lifespan=lifespan,
    title="AMD Resource Manager API",
    swagger_ui_init_oauth={
        "clientId": os.getenv("OPENID_CLIENT_ID", "354a0fa1-35ac-4a6d-9c4d-d661129c2cd0"),
        "scopes": "openid",
    },
)

api_unsecured_router = APIRouter()
api_unsecured_router.include_router(health_router, prefix="/v1")

api_secured_router = APIRouter(
    dependencies=[Depends(create_logged_in_user_in_system), Depends(track_user_activity_from_token)]
)
api_secured_router.include_router(users_router, prefix="/v1")
api_secured_router.include_router(organizations_router, prefix="/v1")
api_secured_router.include_router(clusters_router, prefix="/v1")
api_secured_router.include_router(workloads_router, prefix="/v1")
api_secured_router.include_router(projects_router, prefix="/v1")
api_secured_router.include_router(secrets_router, prefix="/v1")
api_secured_router.include_router(storages_router, prefix="/v1")


app.add_middleware(CamelCaseMiddleware)

app.include_router(api_unsecured_router)
app.include_router(api_secured_router)

# Initialize MCP support AFTER routers are included
mcp = FastApiMCP(app)
mcp.mount()
# Refresh MCP server to ensure all routes are discovered
mcp.setup_server()

# Register exception handlers
app.add_exception_handler(Exception, generic_exception_handler)
app.add_exception_handler(ValueError, value_error_handler)  # type: ignore
app.add_exception_handler(ExceptionGroup, exception_group_handler)
app.add_exception_handler(BaseApiException, base_api_exception_handler)
app.add_exception_handler(NotFoundException, not_found_exception_handler)
app.add_exception_handler(IntegrityError, integrity_error_handler)
app.add_exception_handler(ConflictException, conflict_exception_handler)  # Handles DeletionConflictException too
app.add_exception_handler(ValidationException, validation_exception_handler)
app.add_exception_handler(UploadFailedException, upload_failed_exception_handler)
app.add_exception_handler(ForbiddenException, forbidden_exception_handler)
app.add_exception_handler(UnhealthyException, unhealthy_exception_handler)
app.add_exception_handler(PreconditionNotMetException, precondition_not_met_exception_handler)
app.add_exception_handler(ExternalServiceError, external_service_error_handler)
app.add_exception_handler(InconsistentStateException, inconsistent_state_exception_handler)

setup_instrumentation(app)
