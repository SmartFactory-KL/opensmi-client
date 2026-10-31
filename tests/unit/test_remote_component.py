# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

from unittest.mock import AsyncMock, MagicMock

import pytest
from asyncua import ua
from opensmi.core import MachineryItemState, Signal

from opensmi.client.errors import UnknownStateError
from opensmi.client.remote_component import BaseRemoteComponent, _parse_item_state
from opensmi.client.sample import Quality, Sample


@pytest.mark.parametrize(
    ("val", "expected"),
    [
        (ua.LocalizedText("Executing", "en-US"), MachineryItemState.EXECUTING),
        ("NotExecuting", MachineryItemState.NOT_EXECUTING),
        ("Not Executing", MachineryItemState.NOT_EXECUTING),
        ("NOT_AVAILABLE", MachineryItemState.NOT_AVAILABLE),
        ("outofservice", MachineryItemState.OUT_OF_SERVICE),
        (None, None),
        ("", None),
        (ua.LocalizedText(), None),
    ],
)
def test_parse_item_state(val, expected):
    assert _parse_item_state(val) is expected


def test_parse_item_state_unknown():
    with pytest.raises(UnknownStateError):
        _parse_item_state("Unknown")


def _component() -> BaseRemoteComponent:
    """Bare component without OPC UA connection, only with what the current state handling needs."""
    comp = BaseRemoteComponent.__new__(BaseRemoteComponent)
    comp._current_state = Sample(status=ua.StatusCode(ua.StatusCodes.BadWaitingForInitialData))
    comp._ua_current_state = None
    comp.status_changed = Signal()
    comp._logger = MagicMock()
    return comp


def test_no_current_state_node():
    comp = _component()
    assert comp.current_state is None
    assert comp.current_state_sample is None


def test_waiting_for_initial_state():
    comp = _component()
    comp._ua_current_state = MagicMock()
    assert comp.current_state is None
    assert comp.current_state_sample.status.name == "BadWaitingForInitialData"


@pytest.mark.asyncio
async def test_read_current_state_without_node():
    assert await _component().read_current_state() is None


@pytest.mark.asyncio
async def test_read_current_state():
    comp = _component()
    comp._ua_current_state = MagicMock(read_value=AsyncMock(return_value=ua.LocalizedText("OutOfService")))
    assert await comp.read_current_state() is MachineryItemState.OUT_OF_SERVICE


@pytest.mark.asyncio
async def test_read_current_state_empty():
    comp = _component()
    comp._ua_current_state = MagicMock(read_value=AsyncMock(return_value=ua.LocalizedText()))
    assert await comp.read_current_state() is None


@pytest.mark.asyncio
async def test_read_current_state_unknown():
    comp = _component()
    comp._ua_current_state = MagicMock(read_value=AsyncMock(return_value=ua.LocalizedText("Unknown")))
    with pytest.raises(UnknownStateError):
        await comp.read_current_state()


def _data_value(val, status=ua.StatusCodes.Good) -> ua.DataValue:
    variant = ua.Variant(val) if val is not None else None
    return ua.DataValue(Value=variant, StatusCode=ua.StatusCode(status))


async def _data_change(comp: BaseRemoteComponent, data_value: ua.DataValue) -> list:
    received = []

    async def on_status(component, sample):
        received.append((component, sample))

    comp.status_changed.connect(on_status)
    data = MagicMock()
    data.monitored_item.Value = data_value
    await comp.ua_on_data_change(MagicMock(), data_value.Value.Value, data)
    comp.status_changed.disconnect(on_status)
    return received


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("val", "expected"),
    [
        (ua.LocalizedText("Executing"), MachineryItemState.EXECUTING),
        ("NotAvailable", MachineryItemState.NOT_AVAILABLE),
    ],
)
async def test_data_change(val, expected):
    comp = _component()
    [(component, sample)] = await _data_change(comp, _data_value(val))
    assert component is comp
    assert sample.value is expected
    assert sample.quality is Quality.GOOD
    assert comp.current_state is expected


@pytest.mark.asyncio
@pytest.mark.parametrize("val", [None, "", ua.LocalizedText(), "Unknown"])
async def test_data_change_ignores_invalid(val):
    comp = _component()
    await _data_change(comp, _data_value("Executing"))
    assert await _data_change(comp, _data_value(val)) == []
    assert comp.current_state is MachineryItemState.EXECUTING


@pytest.mark.asyncio
async def test_data_change_bad_status():
    comp = _component()
    await _data_change(comp, _data_value("Executing"))
    [(_, sample)] = await _data_change(comp, _data_value(None, ua.StatusCodes.BadCommunicationError))
    assert sample.quality is Quality.BAD
    assert comp.current_state is None


@pytest.mark.asyncio
async def test_data_change_status_only():
    comp = _component()
    await _data_change(comp, _data_value("Executing"))
    [(_, sample)] = await _data_change(comp, _data_value("Executing", ua.StatusCodes.UncertainLastUsableValue))
    assert sample.quality is Quality.UNCERTAIN
    assert comp.current_state is MachineryItemState.EXECUTING
    assert await _data_change(comp, _data_value("Executing", ua.StatusCodes.UncertainLastUsableValue)) == []
