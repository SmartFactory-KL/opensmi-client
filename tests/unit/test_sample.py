# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

from datetime import UTC, datetime

import pytest
from asyncua import ua

from opensmi.client.sample import Quality, Sample

SOURCE_TIME = datetime(2026, 10, 31, 12, 0, tzinfo=UTC)
SERVER_TIME = datetime(2026, 10, 31, 12, 0, 1, tzinfo=UTC)


def test_defaults():
    sample = Sample()
    assert sample.value is None
    assert sample.variant is None
    assert sample.status.is_good()
    assert sample.quality is Quality.GOOD
    assert sample.timestamp is None


@pytest.mark.parametrize(
    ("status", "quality"),
    [
        (ua.StatusCodes.Good, Quality.GOOD),
        (ua.StatusCodes.UncertainLastUsableValue, Quality.UNCERTAIN),
        (ua.StatusCodes.BadWaitingForInitialData, Quality.BAD),
    ],
)
def test_quality(status, quality):
    assert Sample(status=ua.StatusCode(status)).quality is quality


def test_timestamp_prefers_source():
    assert Sample(source_timestamp=SOURCE_TIME, server_timestamp=SERVER_TIME).timestamp == SOURCE_TIME
    assert Sample(server_timestamp=SERVER_TIME).timestamp == SERVER_TIME


def test_from_data_value():
    variant = ua.Variant(42, ua.VariantType.Int32)
    data_value = ua.DataValue(Value=variant, SourceTimestamp=SOURCE_TIME, ServerTimestamp=SERVER_TIME)

    sample = Sample.from_data_value(data_value)

    assert sample.value == 42
    assert sample.variant == variant
    assert sample.quality is Quality.GOOD
    assert sample.source_timestamp == SOURCE_TIME
    assert sample.server_timestamp == SERVER_TIME


def test_from_data_value_converts():
    data_value = ua.DataValue(Value=ua.Variant(42, ua.VariantType.Int32))
    assert Sample.from_data_value(data_value, lambda v: str(v.Value)).value == "42"


def test_from_data_value_bad_without_value():
    data_value = ua.DataValue(Value=None, StatusCode=ua.StatusCode(ua.StatusCodes.BadCommunicationError))

    sample = Sample.from_data_value(data_value, lambda _: pytest.fail("convert called without variant"))

    assert sample.value is None
    assert sample.variant is None
    assert sample.quality is Quality.BAD
    assert sample.status.name == "BadCommunicationError"


def test_from_data_value_without_status_is_good():
    data_value = ua.DataValue(Value=ua.Variant(1.5))
    object.__setattr__(data_value, "StatusCode", None)  # some servers omit it
    assert Sample.from_data_value(data_value).quality is Quality.GOOD
