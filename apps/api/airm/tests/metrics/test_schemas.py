# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

from datetime import UTC, datetime, timedelta

import pydantic
import pytest

from app.metrics.constants import MAX_DAYS_FOR_TIMESERIES
from app.metrics.schemas import MetricsTimeRange


def test_metrics_time_range_rejects_start_after_end():
    now = datetime.now(UTC)
    with pytest.raises(pydantic.ValidationError, match="start time must be before end time"):
        MetricsTimeRange(start=now, end=now - timedelta(minutes=1))


def test_metrics_time_range_rejects_start_older_than_max_days():
    now = datetime.now(UTC)
    with pytest.raises(pydantic.ValidationError, match=f"last {MAX_DAYS_FOR_TIMESERIES} days"):
        MetricsTimeRange(start=now - timedelta(days=MAX_DAYS_FOR_TIMESERIES + 1), end=now - timedelta(minutes=1))


def test_metrics_time_range_rejects_future_end():
    now = datetime.now(UTC)
    with pytest.raises(pydantic.ValidationError, match="end time must not be in the future"):
        MetricsTimeRange(start=now - timedelta(minutes=10), end=now + timedelta(minutes=2))
