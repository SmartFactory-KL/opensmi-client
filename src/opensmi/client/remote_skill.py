# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

"""The remote interface for a server-side `BaseSkill`."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Collection, Iterable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, ClassVar

from asyncua import ua
from asyncua.common.methods import call_method
from asyncua.common.node import Node
from asyncua.common.subscription import DataChangeNotif
from asyncua.ua import LocalizedText
from asyncua.ua.status_codes import StatusCodes
from opensmi.core import Signal, SkillState
from opensmi.core.errors import SkillHaltedError, SkillNotSuspendableError
from opensmi.core.paths import ObjectPath
from opensmi.core.subscription_manager import UaDataChangeSubscriber
from opensmi.core.ua_node_util import get_children_browse_names, get_type_definition
from typing_extensions import override

from opensmi.client.browse import BrowseRule
from opensmi.client.remote_callable import RemoteCallable
from opensmi.client.sample import Sample

if TYPE_CHECKING:
    from opensmi.client.remote_component import BaseRemoteComponent
    from opensmi.client.remote_server import RemoteServer


@dataclass(slots=True)
class _RemoteSkillUaNodes:
    """Data class for all `RemoteSkill` OPC UA nodes."""

    state_machine: Node
    current_state: Node
    halt: ua.NodeId
    reset: ua.NodeId
    start: ua.NodeId
    suspend: ua.NodeId | None = None


def _parse_state(val: str | LocalizedText) -> SkillState:
    try:
        state_str: str = val.Text  # type: ignore
    except AttributeError:
        # some servers ignore the node-set datatype specification and use normal strings instead...
        state_str = str(val)

    # assume the worst/safest state
    new_state = SkillState.HALTED if not state_str else SkillState[state_str.upper()]
    return new_state


class RemoteSkill(RemoteCallable, UaDataChangeSubscriber):
    """The remote interface for a server-side `BaseSkill`."""

    _folder: ClassVar[str | None] = "SkillSet"

    _ua_nodes: _RemoteSkillUaNodes

    def __init__(
        self,
        *,
        name: str,
        ua_node: Node,
        server: RemoteServer,
        parent: BaseRemoteComponent,
        browse_rules: Iterable[BrowseRule] | None,
        segment: str | None = None,
    ) -> None:
        """Create a new instance. Must be asynchronously initialized with ``init()`` before use."""
        super().__init__(
            name=name, segment=segment, ua_node=ua_node, server=server, parent=parent, browse_rules=browse_rules
        )

        self._current_state = Sample(
            value=SkillState.HALTED, status=ua.StatusCode(ua.UInt32(StatusCodes.BadWaitingForInitialData))
        )
        self._state_condition = asyncio.Condition()
        self._halt_count = 0  # number of times the skill entered HALTED
        self.state_changed = Signal[RemoteSkill, Sample[SkillState]]()
        """Callback when the current state or its status changed."""

    async def _browse_state_machine(self, ua_node: Node) -> None:
        ua_current_state: Node | None = None
        ua_halt: Node | None = None
        ua_reset: Node | None = None
        ua_start: Node | None = None
        ua_suspend: Node | None = None

        for child, browse_name in (await get_children_browse_names(ua_node)).items():
            match browse_name.Name:
                case "CurrentState":
                    ua_current_state = child
                    await self.server.subscription_manager.subscribe_data_change(handler=self, nodes=[ua_current_state])
                case "Halt":
                    ua_halt = child
                case "Reset":
                    ua_reset = child
                case "Start":
                    ua_start = child
                case "Suspend":
                    ua_suspend = child

        assert ua_current_state is not None
        assert ua_halt is not None
        assert ua_reset is not None
        assert ua_start is not None

        self._ua_nodes = _RemoteSkillUaNodes(
            state_machine=ua_node,
            current_state=ua_current_state,
            halt=ua_halt.nodeid,
            reset=ua_reset.nodeid,
            start=ua_start.nodeid,
            suspend=ua_suspend.nodeid if ua_suspend is not None else None,
        )

        self.logger.debug("Completed of state machine browsing!")

    @override
    def _init_handle_node(self, ua_node: Node, browse_name: ua.QualifiedName) -> list[Awaitable]:
        match browse_name.Name:
            case "StateMachine":
                self._ua_state_machine_node = ua_node
                return [self._browse_state_machine(ua_node)]
            case _:
                self.logger.debug("Found unsupported UA node in skill", ua_node=ua_node, browse_name=browse_name)
        return []

    @property
    def suspendable(self) -> bool:
        """Indicates whether the skill is suspendable."""
        return self._ua_nodes.suspend is not None

    async def start(self, *, wait: bool = False) -> None:
        """Start the skill. With ``wait``, block until it is running (or already completed).

        :raises SkillHaltedError: The skill halted while waiting.
        """
        halt_count = self._halt_count
        await call_method(self._ua_nodes.state_machine, self._ua_nodes.start)
        if wait:
            await self._wait_for_states(target_states=[SkillState.RUNNING, SkillState.COMPLETED], halt_count=halt_count)

    async def reset(self, *, wait: bool = False) -> None:
        """Reset the skill. With ``wait``, block until it is ready.

        :raises SkillHaltedError: The skill halted while waiting.
        """
        halt_count = self._halt_count
        await call_method(self._ua_nodes.state_machine, self._ua_nodes.reset)
        if wait:
            await self._wait_for_states(target_states=[SkillState.READY], halt_count=halt_count)

    async def halt(self, *, wait: bool = False) -> None:
        """Halt the skill. With ``wait``, block until it is halted."""
        halt_count = self._halt_count
        await call_method(self._ua_nodes.state_machine, self._ua_nodes.halt)
        if wait:
            await self._wait_for_states(target_states=[SkillState.HALTED], halt_count=halt_count)

    async def suspend(self, *, wait: bool = False) -> None:
        """Suspend the skill. With ``wait``, block until it is suspended.

        :raises SkillHaltedError: The skill halted while waiting.
        """
        if self._ua_nodes.suspend is not None:
            halt_count = self._halt_count
            await call_method(self._ua_nodes.state_machine, self._ua_nodes.suspend)
            if wait:
                await self._wait_for_states(target_states=[SkillState.SUSPENDED], halt_count=halt_count)
        else:
            msg = f"Skill '{self.name}' is not suspendable!"
            raise SkillNotSuspendableError(msg)

    async def wait_for_state(self, target_state: SkillState) -> None:
        """**Advanced**. Block until the skill reaches the given state.

        Returns immediately if the skill is already in that state. Use ``asyncio.timeout()`` to bound the wait.

        Only the latest state is observed, so short-lived states can be missed and the wait then never returns.
        Prefer stable states (``READY``, ``SUSPENDED``, ``COMPLETED``, ``HALTED``). Avoid transient states
        (e.g. ``STARTING``), and be cautious with ``RUNNING`` for short finite skills.

        :raises SkillHaltedError: The skill halted while waiting for any state other than ``HALTED``.
        """
        await self._wait_for_states([target_state], halt_count=self._halt_count)

    async def _wait_for_states(self, target_states: Collection[SkillState], *, halt_count: int) -> None:
        # halt_count is from before the OPC UA method call
        expect_halt = SkillState.HALTED in target_states

        def _halted_meanwhile() -> bool:
            return not expect_halt and self._halt_count > halt_count

        async with self._state_condition:
            await self._state_condition.wait_for(lambda: self.current_state in target_states or _halted_meanwhile())
            if _halted_meanwhile():
                msg = f"Skill '{self.name}' halted unexpectedly!"
                raise SkillHaltedError(msg)

    async def _handle_state_change(self, data_value: ua.DataValue) -> None:
        try:
            new_sample = Sample.from_data_value(data_value, lambda variant: _parse_state(variant.Value))
        except KeyError:
            self.logger.warning("Received unknown state value, ignoring!", state=data_value.Value)
            return
        if new_sample.value is None:
            new_sample = replace(new_sample, value=SkillState.HALTED)  # no value, e.g. bad status: assume the worst

        async with self._state_condition:
            old_sample = self._current_state
            self._current_state = new_sample
            if new_sample.value == old_sample.value and new_sample.status == old_sample.status:
                return  # e.g. only a new timestamp

            if new_sample.value != old_sample.value:
                if new_sample.value == SkillState.HALTED:
                    self._halt_count += 1
                self._state_condition.notify_all()

        await self.state_changed.send(self, new_sample)

    @override
    async def ua_on_data_change(self, node: Node, val: Any, data: DataChangeNotif) -> None:  # type: ignore
        """Handle current state data change notifications from OPC UA."""
        await self._handle_state_change(data.monitored_item.Value)  # only subscribed to the current state

    @property
    def current_state(self) -> SkillState:
        """Cached current state of the remote skill.

        Is ``HALTED`` (the safest assumption) until the server reported a state, and while it reports no value, e.g.
        with a bad status (see `current_state_sample`).
        """
        state = self._current_state.value
        return state if state is not None else SkillState.HALTED

    @property
    def current_state_sample(self) -> Sample[SkillState]:
        """Cached current state with its status and timestamps.

        Has the status ``BadWaitingForInitialData`` until the server reported a state.
        """
        return self._current_state

    async def read_current_state(self) -> SkillState:
        """Read the current state of the remote skill."""
        ua_value = await self._ua_nodes.current_state.read_value()
        return _parse_state(ua_value)

    @override
    async def ua_read_type(self) -> str:
        """Read the OPC UA type, resolved from node ID browse name."""
        # self.ua_node is of type SkillElementType "SkillExecution"
        parent_node = await self.ua_node.get_parent()
        assert parent_node is not None
        self._ua_type = await get_type_definition(parent_node)
        return self._ua_type

    @property
    def is_finite(self) -> bool:
        """Whether the remote skill is finite or not (= continuous)."""
        return self.ua_type.lower().startswith("finite")


class RemoteSkillCheck(RemoteSkill):
    """A feasibility or precondition check of a skill.

    For now a skill-like object of the component, like the skill itself; only its path lies below its skill, e.g.
    ``/M1/SkillSet/Pick/FeasibilityCheck``. Its ``segment`` is the check's browse name.
    """

    def __init__(self, *, skill: RemoteSkill, **kwargs: Any) -> None:
        """Create a new instance for a check of ``skill``. Must be asynchronously initialized with ``init()``."""
        self._skill = skill
        super().__init__(**kwargs)

    @property
    def skill(self) -> RemoteSkill:
        """The skill this check belongs to."""
        return self._skill

    @property
    @override
    def path(self) -> ObjectPath:
        return self._skill.path / self._segment
