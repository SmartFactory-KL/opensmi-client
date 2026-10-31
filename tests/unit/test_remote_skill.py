# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

import asyncio
from unittest.mock import MagicMock

import pytest
from asyncua import ua
from opensmi.core import Signal, SkillState

from opensmi.client.remote_skill import RemoteSkill
from opensmi.client.sample import Quality, Sample


def _skill() -> RemoteSkill:
    """Bare skill without OPC UA connection, only with what the state handling needs."""
    skill = RemoteSkill.__new__(RemoteSkill)
    skill._current_state = Sample(
        value=SkillState.HALTED, status=ua.StatusCode(ua.StatusCodes.BadWaitingForInitialData)
    )
    skill._state_condition = asyncio.Condition()
    skill._halt_count = 0
    skill.state_changed = Signal()
    skill._logger = MagicMock()
    return skill


def _data_value(val, status=ua.StatusCodes.Good) -> ua.DataValue:
    variant = ua.Variant(val) if val is not None else None
    return ua.DataValue(Value=variant, StatusCode=ua.StatusCode(status))


async def _state_change(skill: RemoteSkill, data_value: ua.DataValue) -> list[Sample]:
    received = []

    async def on_state(_skill, sample):
        received.append(sample)

    skill.state_changed.connect(on_state)
    await skill._handle_state_change(data_value)
    skill.state_changed.disconnect(on_state)
    return received


def test_initial_state():
    skill = _skill()
    assert skill.current_state is SkillState.HALTED
    assert skill.current_state_sample.status.name == "BadWaitingForInitialData"


@pytest.mark.asyncio
async def test_state_change():
    skill = _skill()
    [sample] = await _state_change(skill, _data_value(ua.LocalizedText("Ready")))
    assert sample.value is SkillState.READY
    assert sample.quality is Quality.GOOD
    assert skill.current_state is SkillState.READY


@pytest.mark.asyncio
async def test_unknown_state_is_ignored():
    skill = _skill()
    await _state_change(skill, _data_value("Ready"))
    assert await _state_change(skill, _data_value("Unknown")) == []
    assert skill.current_state is SkillState.READY


@pytest.mark.asyncio
async def test_bad_status_assumes_halted():
    skill = _skill()
    await _state_change(skill, _data_value("Running"))
    [sample] = await _state_change(skill, _data_value(None, ua.StatusCodes.BadCommunicationError))
    assert sample.value is SkillState.HALTED
    assert sample.quality is Quality.BAD
    assert skill._halt_count == 1


@pytest.mark.asyncio
async def test_status_only_change_does_not_count_halt():
    skill = _skill()
    await _state_change(skill, _data_value("Running"))
    await _state_change(skill, _data_value("Halted"))
    assert skill._halt_count == 1
    [sample] = await _state_change(skill, _data_value("Halted", ua.StatusCodes.UncertainLastUsableValue))
    assert sample.quality is Quality.UNCERTAIN
    assert skill._halt_count == 1
    assert await _state_change(skill, _data_value("Halted", ua.StatusCodes.UncertainLastUsableValue)) == []


@pytest.mark.asyncio
async def test_wait_for_state():
    skill = _skill()
    waiter = asyncio.create_task(skill.wait_for_state(SkillState.RUNNING))
    await asyncio.sleep(0)
    assert not waiter.done()
    await _state_change(skill, _data_value("Running"))
    await asyncio.wait_for(waiter, timeout=1)
