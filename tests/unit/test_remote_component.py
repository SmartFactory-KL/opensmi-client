# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

from unittest.mock import AsyncMock, MagicMock

import pytest
from asyncua import ua
from opensmi.core import MachineryItemState, Signal

from opensmi.client.errors import UnknownStateError
from opensmi.client.remote_component import BaseRemoteComponent, _parse_item_state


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
    comp._current_state = None
    comp._ua_current_state = None
    comp.status_changed = Signal()
    comp._logger = MagicMock()
    return comp


def test_no_current_state_node():
    assert _component().current_state is None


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


async def _data_change(comp: BaseRemoteComponent, val) -> list:
    received = []

    async def on_status(component, state):
        received.append((component, state))

    comp.status_changed.connect(on_status)
    await comp.ua_on_data_change(MagicMock(), val, MagicMock())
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
    assert await _data_change(comp, val) == [(comp, expected)]
    assert comp.current_state is expected


@pytest.mark.asyncio
@pytest.mark.parametrize("val", [None, "", ua.LocalizedText(), "Unknown"])
async def test_data_change_ignores_invalid(val):
    comp = _component()
    comp._current_state = MachineryItemState.EXECUTING
    assert await _data_change(comp, val) == []
    assert comp.current_state is MachineryItemState.EXECUTING
