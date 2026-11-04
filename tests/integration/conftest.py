# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

"""A real opensmi-server with every kind of OpenSMI object, and a client connected to it.

The machine has a nested component, a resource, a method, a skill with a feasibility and a precondition check, variable
groups, a variable shared by two groups, lock and users. Raw asyncua variables with names opensmi-server would never
produce (``/``, empty, the same name in another namespace) cover the client's sanitizing and suffixing, and a raw
variable referenced by two groups with ``HasComponent`` covers an owner nothing decides.

`legacy_server` rebuilds the layout of servers before opensmi-server 0.3: no ``Objects/Users``, every machine lists the
same user nodes in its ``MachineryBuildingBlocks/Users``.
"""

from __future__ import annotations

import socket
from collections.abc import AsyncGenerator

import pytest_asyncio
from asyncua import ua
from opensmi.core.nodesets import SmartFactoryMachineSetNodeIds
from opensmi.core.ua_node_util import get_child_without_ns
from opensmi.server import (
    BaseComponent,
    BaseMachine,
    BaseMachineryItem,
    BaseMethod,
    BaseSkillFinite,
    Monitoring,
    ParameterSet,
    Server,
    UaVariable,
)
from opensmi.server.base_feasibility_check import BaseFeasibilityCheck
from opensmi.server.base_precondition_check import BasePreconditionCheck
from opensmi.server.config import ServerConfiguration
from opensmi.server.mixins import (
    MonitoringMixin,
    NotificationForwarderMixin,
    ParameterSetMixin,
    ParentMixin,
    ResourcesMixin,
)
from opensmi.server.resource import ResourceDefinition
from typing_extensions import override

from opensmi.client import RemoteServer

USERNAME = "developer"
PASSWORD = "developer"
FOREIGN_NAMESPACE = "urn:opensmi-client:tests:foreign"
"""Namespace of the raw variables, so one of them can share a browse name with an OpenSMI variable."""


class _SkillParameterSet(ParameterSet):
    Speed = UaVariable(1.0)


class _Skill(ParameterSetMixin[_SkillParameterSet], BaseSkillFinite):
    @override
    async def _handle_running(self) -> None:
        pass


class _FeasibilityCheck(BaseFeasibilityCheck):
    @override
    async def _handle_running(self) -> None:
        pass


class _PreconditionCheck(BasePreconditionCheck):
    @override
    async def _handle_running(self) -> None:
        pass


class _Method(ParentMixin[BaseMachineryItem], BaseMethod):
    @override
    async def execute_method(self) -> None:
        pass


class _Component(ParentMixin[BaseMachineryItem], NotificationForwarderMixin, BaseComponent):
    @override
    async def _write_identification(self) -> None:
        await self.identification.SerialNumber.write("component-1")
        await self.identification.Manufacturer.write(ua.LocalizedText("SmartFactory KL", "en"))

    @override
    async def _init(self) -> None:
        await super()._init()
        await self.add_skill(_Skill(name="Grip"))
        if isinstance(self.parent, BaseMachine):
            await self.add_component(_Component(name="Finger"))


class _MachineParameterSet(ParameterSet):
    Force = UaVariable(1.0)


class _MachineMonitoring(Monitoring):
    Temperature = UaVariable(20.0)


class TestMachine(
    MonitoringMixin[_MachineMonitoring],
    ParameterSetMixin[_MachineParameterSet],
    ResourcesMixin,
    BaseMachine,
):
    """Machine ``M1`` with one object of every OpenSMI kind."""

    @override
    async def _write_identification(self) -> None:
        await self.identification.SerialNumber.write("machine-1")
        await self.identification.ProductInstanceUri.write("urn:opensmi-client:tests:machine-1")
        await self.identification.Manufacturer.write(ua.LocalizedText("SmartFactory KL", "en"))

    @override
    async def _init(self) -> None:
        await super()._init()
        skill = await self.add_skill(_Skill(name="Pick"))
        await skill.add_feasibility_check(_FeasibilityCheck())
        await skill.add_precondition_check(_PreconditionCheck())
        await self.add_method(_Method(name="Home"))
        await self.add_method(_Method(name="Pick"))  # same name as a skill
        await self.add_component(_Component(name="Gripper"))
        await self.resources.add(ResourceDefinition(asset_id="snr-1", component_name="Battery", resource_class="Pack"))
        # a variable listed in two groups: owned by ParameterSet, also in Monitoring
        await self.monitoring.add(self.parameter_set.Force)


async def _add_raw_variables(server: Server, machine: TestMachine) -> None:
    """Add variables with names opensmi-server would never create, directly through asyncua."""
    monitoring = machine.monitoring.ua_node
    foreign = await server.ua_server.register_namespace(FOREIGN_NAMESPACE)
    own = server.ua_get_namespace_index(SmartFactoryMachineSetNodeIds.URI)
    await monitoring.add_variable(ua.NodeId(ua.String("raw.slash"), own), ua.QualifiedName("Pick/Place", own), 1.0)
    await monitoring.add_variable(ua.NodeId(ua.String("raw.empty"), own), ua.QualifiedName("", own), 2.0)
    await monitoring.add_variable(
        ua.NodeId(ua.String("raw.duplicate"), ua.Int16(foreign)), ua.QualifiedName("Temperature", foreign), 3.0
    )
    # owned by two groups, nothing decides which one
    shared = await machine.parameter_set.ua_node.add_variable(
        ua.NodeId(ua.String("raw.shared"), own), ua.QualifiedName("Shared", own), 4.0
    )
    await monitoring.add_reference(shared.nodeid, ua.object_ids.ObjectIds.HasComponent)


class _PlainMachine(BaseMachine):
    """A machine without any objects of its own."""

    @override
    async def _write_identification(self) -> None:
        await self.identification.SerialNumber.write("machine-2")
        await self.identification.ProductInstanceUri.write("urn:opensmi-client:tests:machine-2")
        await self.identification.Manufacturer.write(ua.LocalizedText("SmartFactory KL", "en"))


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def opensmi_server() -> AsyncGenerator[tuple[Server, TestMachine, str]]:
    """A started opensmi-server with `TestMachine` as ``M1``; yields the server, the machine and the URL."""
    port = _free_port()
    config = ServerConfiguration()
    config.ua_server.endpoint_address = f"opc.tcp://127.0.0.1:{port}/server"
    machine = TestMachine(name="M1")  # pyright: ignore[reportAbstractUsage]  ua_log_* come from mixins at runtime
    async with Server(config=config) as server:
        await server.add_machine(machine)
        await server.add_machine(_PlainMachine(name="M2"))  # pyright: ignore[reportAbstractUsage]
        await _add_raw_variables(server, machine)
        await server.start(blocking=False)
        yield server, machine, f"opc.tcp://127.0.0.1:{port}/server"


async def _move_users_to_the_machines(server: Server) -> None:
    """Replace ``Objects/Users`` by a ``Users`` folder per machine, each referencing the same user nodes."""
    users = [user.ua_node for user in server.users]
    await server.users.ua_node.delete(recursive=False)
    for machine in server.machines:
        building_blocks = await get_child_without_ns(machine.ua_node, browse_name="MachineryBuildingBlocks")
        folder = await building_blocks.add_object(
            ua.NodeId(ua.String(f"legacy.{machine.name}.Users"), ua.Int16(1)),
            ua.QualifiedName("Users", server.ua_get_namespace_index(SmartFactoryMachineSetNodeIds.URI)),
            objecttype=server.ua_get_node_id(SmartFactoryMachineSetNodeIds.UsersType),
            instantiate_optional=False,  # no "User<no>" placeholder child
        )
        for user in users:
            await folder.add_reference(user.nodeid, ua.object_ids.ObjectIds.HasComponent)


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def legacy_server() -> AsyncGenerator[tuple[Server, str]]:
    """A started opensmi-server with two machines, rebuilt to the layout before opensmi-server 0.3."""
    port = _free_port()
    config = ServerConfiguration()
    config.ua_server.endpoint_address = f"opc.tcp://127.0.0.1:{port}/server"
    async with Server(config=config) as server:
        await server.add_machine(_PlainMachine(name="M1"))  # pyright: ignore[reportAbstractUsage]
        await server.add_machine(_PlainMachine(name="M2"))  # pyright: ignore[reportAbstractUsage]
        await _move_users_to_the_machines(server)
        await server.start(blocking=False)
        yield server, f"opc.tcp://127.0.0.1:{port}/server"


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def client(opensmi_server) -> AsyncGenerator[RemoteServer]:
    """A client connected to `opensmi_server`, fully browsed."""
    _, _, url = opensmi_server
    async with RemoteServer(url, username=USERNAME, password=PASSWORD, auto_reconnect=False) as remote:
        yield remote
