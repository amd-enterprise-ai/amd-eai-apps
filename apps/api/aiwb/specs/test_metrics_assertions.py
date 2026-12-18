# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for the inference-metric response assertion (scraped-value detection)."""

import sys
from pathlib import Path

import pytest

# Add libraries to path so MetricsAssertions is importable
sys.path.insert(0, str(Path(__file__).parent / "libraries"))

from MetricsAssertions import (
    api_key_request_count_should_reflect_traffic,
    api_key_usage_metrics_should_reflect_traffic,
    api_key_usage_totals_should_reflect_traffic,
    metric_response_should_carry_a_scraped_value,
)


def _timeseries(*values: float | None) -> dict:
    return {"data": [{"metadata": {"label": "requests"}, "values": [{"value": v} for v in values]}]}


def test_scalar_value_passes():
    metric_response_should_carry_a_scraped_value({"data": 42.0})


def test_scalar_zero_passes():
    metric_response_should_carry_a_scraped_value({"data": 0})


def test_timeseries_with_a_value_passes():
    metric_response_should_carry_a_scraped_value(_timeseries(None, 3.0, None))


def test_timeseries_with_zero_value_passes():
    # A scraped 0 is a real datapoint and must count.
    metric_response_should_carry_a_scraped_value(_timeseries(None, 0.0))


def test_all_null_timeseries_fails():
    # The regression: the collector scraped nothing, so every datapoint is null.
    with pytest.raises(AssertionError, match="no non-null datapoint"):
        metric_response_should_carry_a_scraped_value(_timeseries(None, None, None))


def test_empty_timeseries_fails():
    with pytest.raises(AssertionError, match="empty"):
        metric_response_should_carry_a_scraped_value({"data": []})


def test_missing_data_field_fails():
    with pytest.raises(AssertionError, match="no 'data' field"):
        metric_response_should_carry_a_scraped_value({"range": {}})


def _key_metrics(
    requests: int = 3,
    total: int = 120,
    inp: list[dict] | None = None,
    out: list[dict] | None = None,
) -> dict:
    inp = [{"date": "t", "svc": 80.0}] if inp is None else inp
    out = [{"date": "t", "svc": 40.0}] if out is None else out
    return {
        "stats": {"totalRequests": requests, "totalTokens": total},
        "tokensOverTime": {"input": inp, "output": out},
    }


def test_api_key_usage_with_requests_and_tokens_passes():
    api_key_usage_metrics_should_reflect_traffic(_key_metrics(), 3)


def test_api_key_usage_with_too_few_requests_reports_actual_values():
    with pytest.raises(AssertionError, match=r"at least 3 requests.*requests=2"):
        api_key_usage_metrics_should_reflect_traffic(_key_metrics(requests=2), 3)


def test_api_key_usage_without_tokens_reports_actual_values():
    body = _key_metrics(total=0, inp=[{"date": "t", "svc": 0.0}], out=[])
    with pytest.raises(AssertionError, match=r"non-zero.*total_tokens=0, input_tokens=0.0, output_tokens=0"):
        api_key_usage_metrics_should_reflect_traffic(body, 3)


def test_api_key_usage_with_only_input_tokens_fails():
    with pytest.raises(AssertionError, match="output_tokens=0"):
        api_key_usage_metrics_should_reflect_traffic(_key_metrics(out=[]), 3)


def test_api_key_usage_malformed_response_fails_with_body():
    with pytest.raises(AssertionError, match="lacks"):
        api_key_usage_metrics_should_reflect_traffic({"detail": "bad"}, 3)


def test_api_key_totals_ignore_a_zero_increase_series():
    body = _key_metrics(requests=1, total=50, inp=[{"date": "t", "svc": 0.0}], out=[])
    api_key_usage_totals_should_reflect_traffic(body, 1)


def test_api_key_totals_without_tokens_report_actual_values():
    with pytest.raises(AssertionError, match=r"requests=1, total_tokens=0"):
        api_key_usage_totals_should_reflect_traffic(_key_metrics(requests=1, total=0), 1)


def test_api_key_totals_with_too_few_requests_fail():
    with pytest.raises(AssertionError, match="requests=0"):
        api_key_usage_totals_should_reflect_traffic(_key_metrics(requests=0), 1)


def test_api_key_request_count_passes_without_tokens():
    # Transcription carries no token usage, so a token-less key must still pass.
    body = {"stats": {"totalRequests": 3, "successfulRequests": 3, "totalTokens": 0}}
    api_key_request_count_should_reflect_traffic(body, 3)


def test_api_key_request_count_ignores_failed_requests():
    # Rejected retries inflate totalRequests; they must not stand in for missing successes.
    body = {"stats": {"totalRequests": 5, "successfulRequests": 2}}
    with pytest.raises(AssertionError, match="at least 3 successful requests; endpoint reports 2"):
        api_key_request_count_should_reflect_traffic(body, 3)


def test_api_key_request_count_malformed_response_fails_with_body():
    with pytest.raises(AssertionError, match="lacks 'successfulRequests'"):
        api_key_request_count_should_reflect_traffic({"stats": {"totalRequests": 3}}, 3)
