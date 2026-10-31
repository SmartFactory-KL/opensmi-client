# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from asyncua import ua
from opensmi.core import Signal

from opensmi.client.remote_variable import RemoteVariable
from opensmi.client.sample import Quality, Sample

TIME_1 = datetime(2026, 10, 31, 12, 0, tzinfo=UTC)
TIME_2 = datetime(2026, 10, 31, 12, 0, 1, tzinfo=UTC)


def _variable() -> RemoteVariable:
    """Bare variable without OPC UA connection, only with what the value handling needs."""
    var = RemoteVariable.__new__(RemoteVariable)
    var._sample = Sample(status=ua.StatusCode(ua.StatusCodes.BadWaitingForInitialData))
    var._valid_values = {}
    var.value_changed = Signal()
    var._logger = MagicMock()
    return var


def _data_value(value, *, status=ua.StatusCodes.Good, time=TIME_1) -> ua.DataValue:
    return ua.DataValue(
        Value=ua.Variant(value, ua.VariantType.Int32) if value is not None else None,
        StatusCode=ua.StatusCode(status),
        SourceTimestamp=time,
    )


async def _update(var: RemoteVariable, data_value: ua.DataValue) -> list[Sample]:
    received = []

    async def on_change(_var, sample):
        received.append(sample)

    var.value_changed.connect(on_change)
    await var.update_from_data_value(data_value)
    var.value_changed.disconnect(on_change)
    return received


def test_initial_sample():
    var = _variable()
    assert var.value is None
    assert var.sample.status.name == "BadWaitingForInitialData"
    assert var.raw_value == ua.Variant()


@pytest.mark.asyncio
async def test_value_change():
    var = _variable()
    [sample] = await _update(var, _data_value(42))

    assert sample is var.sample
    assert var.value == 42
    assert var.raw_value == ua.Variant(42, ua.VariantType.Int32)
    assert var.timestamp == TIME_1
    assert sample.quality is Quality.GOOD


@pytest.mark.asyncio
async def test_status_change_without_value_change():
    var = _variable()
    await _update(var, _data_value(42))
    [sample] = await _update(var, _data_value(42, status=ua.StatusCodes.UncertainLastUsableValue))
    assert sample.quality is Quality.UNCERTAIN


@pytest.mark.asyncio
async def test_timestamp_only_change_updates_cache_without_signal():
    var = _variable()
    await _update(var, _data_value(42))
    assert await _update(var, _data_value(42, time=TIME_2)) == []
    assert var.timestamp == TIME_2


@pytest.mark.asyncio
async def test_bad_value_without_variant():
    var = _variable()
    await _update(var, _data_value(42))
    [sample] = await _update(var, _data_value(None, status=ua.StatusCodes.BadCommunicationError))

    assert sample.quality is Quality.BAD
    assert var.value is None
    assert var.raw_value == ua.Variant()


@pytest.mark.asyncio
async def test_none_is_ignored():
    var = _variable()
    assert await _update(var, None) == []
    assert var.sample.status.name == "BadWaitingForInitialData"
