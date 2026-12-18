# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Robot Framework library for asserting on inference metric responses."""

from robot.api.deco import keyword


def _timeseries_has_scraped_value(data: list) -> bool:
    """True if any nested datapoint in a MetricsTimeseries carries a non-null value.

    A MetricsTimeseries always serializes a non-empty ``data`` wrapper (one entry per
    series, each with a ``values`` list), and missing datapoints are filled with
    ``value: null``. So a non-empty wrapper does not prove anything was scraped — only a
    non-null nested value does. A numeric ``0`` counts as scraped.
    """
    for series in data:
        for point in series.get("values", []):
            if point.get("value") is not None:
                return True
    return False


@keyword("Metric Response Should Carry A Scraped Value")
def metric_response_should_carry_a_scraped_value(body: dict) -> None:
    """Assert the metric response proves the collector scraped a value.

    Handles the three response shapes the inference metric endpoint returns:
      - MetricsScalar / MetricsScalarWithRange: ``data`` is a number (``0`` counts).
      - MetricsTimeseries: ``data`` is a list of series; at least one nested datapoint
        value must be non-null (numeric ``0`` counts). An all-null timeseries means the
        collector never scraped the deployment — the regression this test guards — and fails.
    """
    if not isinstance(body, dict) or "data" not in body:
        raise AssertionError(f"Metric response has no 'data' field; got: {body}")
    data = body["data"]
    # bool is an int subclass, but a metric value is never a bool; guard anyway.
    if isinstance(data, (int, float)) and not isinstance(data, bool):
        return
    if isinstance(data, list):
        if not data:
            raise AssertionError(f"Metric timeseries 'data' is empty; got: {body}")
        if not _timeseries_has_scraped_value(data):
            raise AssertionError(
                f"Metric timeseries carries no non-null datapoint — the collector scraped "
                f"nothing for this deployment; got: {body}"
            )
        return
    raise AssertionError(f"Unexpected metric 'data' shape {type(data).__name__}; got: {body}")


def _sum_series(points: list) -> float:
    """Sum every per-service value across datapoints, ignoring the ``date`` label."""
    return sum(
        value
        for point in points
        for key, value in point.items()
        if key != "date" and isinstance(value, (int, float)) and not isinstance(value, bool)
    )


@keyword("Api Key Usage Metrics Should Reflect Traffic")
def api_key_usage_metrics_should_reflect_traffic(body: dict, min_requests: int) -> None:
    """Assert an API key's usage metrics account for ``min_requests`` gateway requests.

    Requires at least ``min_requests`` total requests and non-zero input and output
    tokens. Every failure reports the endpoint's actual values so a dropped metric
    pipeline is distinguishable from a slow one.
    """
    try:
        stats = body["stats"]
        total_requests = stats["totalRequests"]
        total_tokens = stats["totalTokens"]
        tokens = body["tokensOverTime"]
        input_tokens = _sum_series(tokens["input"])
        output_tokens = _sum_series(tokens["output"])
    except (KeyError, TypeError) as error:
        raise AssertionError(f"API key metrics response lacks {error}; got: {body}") from error
    actual = (
        f"requests={total_requests}, total_tokens={total_tokens}, "
        f"input_tokens={input_tokens}, output_tokens={output_tokens}"
    )
    if total_requests < int(min_requests):
        raise AssertionError(f"Expected at least {min_requests} requests; endpoint reports {actual}")
    if total_tokens <= 0 or input_tokens <= 0 or output_tokens <= 0:
        raise AssertionError(f"Expected non-zero input and output tokens; endpoint reports {actual}")


@keyword("Api Key Request Count Should Reflect Traffic")
def api_key_request_count_should_reflect_traffic(body: dict, min_requests: int) -> None:
    """Assert the scalar totals show at least ``min_requests`` successful requests.

    Successful requests are counted because the sender counts only accepted requests;
    rejected retries would otherwise make up for missing ones. Tokens are not checked:
    the gateway records no token usage for audio transcription, so speech-to-text
    traffic is visible on a key only as a request count.
    """
    try:
        successful_requests = body["stats"]["successfulRequests"]
    except (KeyError, TypeError) as error:
        raise AssertionError(f"API key metrics response lacks {error}; got: {body}") from error
    if successful_requests < int(min_requests):
        raise AssertionError(
            f"Expected at least {min_requests} successful requests; endpoint reports {successful_requests}"
        )


@keyword("Api Key Usage Totals Should Reflect Traffic")
def api_key_usage_totals_should_reflect_traffic(body: dict, min_requests: int) -> None:
    """Assert the scalar totals show ``min_requests`` requests and some tokens.

    Only ``stats`` is checked: the windowed per-type token series use increase(), which a
    cold key can report as zero, so they cannot serve as a warm-up baseline.
    """
    try:
        total_requests = body["stats"]["totalRequests"]
        total_tokens = body["stats"]["totalTokens"]
    except (KeyError, TypeError) as error:
        raise AssertionError(f"API key metrics response lacks {error}; got: {body}") from error
    if total_requests < int(min_requests) or total_tokens <= 0:
        raise AssertionError(
            f"Expected at least {min_requests} requests and non-zero tokens; "
            f"endpoint reports requests={total_requests}, total_tokens={total_tokens}"
        )
