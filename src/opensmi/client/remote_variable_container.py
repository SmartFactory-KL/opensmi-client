# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

"""Various containers for `RemoteVariable`. The containers themselves are `RemoteUaObject`."""

from collections.abc import Awaitable, Iterator, Mapping
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from asyncua import ua
from asyncua.common.node import Node
from asyncua.ua.object_ids import ObjectIds
from opensmi.core.paths import node_id_order, unique_segments
from typing_extensions import override

from opensmi.client.common import gather
from opensmi.client.remote_ua_object import RemoteUaObject
from opensmi.client.remote_variable import RemoteVariable

if TYPE_CHECKING:
    from opensmi.client.remote_server import RemoteServer

_ParentType = TypeVar("_ParentType", bound="RemoteUaObject")


def _node_id(node_id: ua.NodeId) -> ua.NodeId:
    """Return a plain `ua.NodeId` for a (possibly expanded) one, usable as key of the server's object table."""
    return ua.NodeId(Identifier=node_id.Identifier, NamespaceIndex=node_id.NamespaceIndex)


class RemoteVariableContainer(RemoteUaObject[_ParentType], Generic[_ParentType]):
    """Container for `RemoteVariable`. Is itself an `RemoteUaObject`."""

    def __init__(
        self,
        *,
        name: str | ua.LocalizedText,
        ua_node: Node | None,
        parent: _ParentType,
        server: "RemoteServer",
        **kwargs,
    ) -> None:
        """Create a new instance. Must be asynchronously initialized with ``init()`` before use."""
        super().__init__(name=name, ua_node=ua_node, parent=parent, server=server, **kwargs)
        self._variables: dict[str, RemoteVariable] = {}

    async def _browse_variable(self, ua_node: Node, name: str, segment: str) -> None:
        try:
            var = RemoteVariable(name=name, segment=segment, ua_node=ua_node, server=self.server, parent=self)
            await var.init()
            await var.ua_read_type()
            self._variables[segment] = var
        except BaseException as err:
            err.add_note(f"Failed to initialize variable {name} @ {ua_node.nodeid.to_string()}")
            raise

    @override
    async def _init(self) -> None:
        """Discover our remote variables.

        A variable listed in several containers belongs to the one referencing it with ``HasComponent``; containers
        referencing it with ``Organizes`` only get an alias, attached by the server once everything is browsed. Only
        reference types decide, NodeIds are never interpreted. If several containers reference it with
        ``HasComponent``, nothing decides: the first in NodeId order owns it, with a warning.
        """
        references = await self.ua_node.get_references(
            refs=ObjectIds.HierarchicalReferences,
            direction=ua.BrowseDirection.Forward,
            nodeclassmask=ua.NodeClass.Variable,
            includesubtypes=True,
        )
        to_definition = self.server.ua_to_node_id_definition
        segments = unique_segments((to_definition(ref.NodeId), ref.BrowseName.Name or "") for ref in references)
        owned = [ref for ref in references if ref.ReferenceTypeId != ua.NodeId(ua.Int32(ObjectIds.Organizes))]
        owners = await self._owners([_node_id(ref.NodeId) for ref in owned])

        tasks: list[Awaitable] = []
        for ref in references:
            node_id = _node_id(ref.NodeId)
            segment = segments[to_definition(ref.NodeId)]
            if ref in owned and owners.get(node_id, self.ua_node.nodeid) == self.ua_node.nodeid:
                if node_id in owners:
                    self.logger.warning(
                        "Variable has several owning containers (HasComponent), chose the first in NodeId order",
                        path=str(self.path / segment),
                        node_id=node_id.to_string(),
                    )
                tasks.append(
                    self._browse_variable(self.server.ua_client.get_node(node_id), ref.BrowseName.Name, segment)
                )
            else:
                self.server._pending_aliases.append((self, node_id, segment))  # noqa: SLF001

        self.init_exceptions.extend(await gather(tasks))

    async def _owners(self, node_ids: list[ua.NodeId]) -> dict[ua.NodeId, ua.NodeId]:
        """Return the owning container of each variable that more than one container references with HasComponent.

        One batched inverse browse for all ``node_ids``; the owner is the first parent in NodeId order.
        """
        if not node_ids:
            return {}
        params = ua.BrowseParameters()
        for node_id in node_ids:
            description = ua.BrowseDescription()
            description.NodeId = node_id
            description.BrowseDirection = ua.BrowseDirection.Inverse
            description.ReferenceTypeId = ua.NodeId(ua.Int32(ObjectIds.HasComponent))
            description.IncludeSubtypes = True
            description.ResultMask = ua.BrowseResultMask.All
            params.NodesToBrowse.append(description)
        results = await self.server.ua_client.uaclient.browse(params)

        to_definition = self.server.ua_to_node_id_definition
        owners: dict[ua.NodeId, ua.NodeId] = {}
        for node_id, result in zip(node_ids, results, strict=True):
            parents = [_node_id(ref.NodeId) for ref in result.References]
            if len(parents) > 1:
                owners[node_id] = min(parents, key=lambda parent: node_id_order(to_definition(parent)))
        return owners

    def _list_alias(self, variable: RemoteVariable, segment: str) -> None:
        """List ``variable``, owned by another container, here under ``segment``."""
        variable._add_alias(self.path / segment)  # noqa: SLF001
        self._variables[segment] = variable

    async def read_all(self) -> Mapping[str, Any]:
        """Read all contained variables."""
        return {variable.name: await variable.read_value() for variable in self}

    async def write_all(self, values: Mapping[str, Any]) -> None:
        """Write all given values to the corresponding variables."""
        for name, value in values.items():
            await self[name].write_value(value)

    def __getitem__(self, name: str) -> RemoteVariable:
        """Get a `RemoteVariable` by the given ``name``.

        :raises KeyError: If no variable with given name exists.
        """
        child = self._variables.get(name)
        if child is not None:
            return child
        msg = f"No RemoteVariable named '{name}' contained in {self.path}!"
        raise KeyError(msg)

    def __contains__(self, key: object) -> bool:
        """Whether a variable with given ``name`` exists in this container."""
        return key in self._variables

    def __len__(self) -> int:
        """Return the number of contained `RemoteVariable`."""
        return len(self._variables)

    def __iter__(self) -> Iterator[RemoteVariable]:
        """Iterate over all contained `RemoteVariable`."""
        return iter(self._variables.values())


class Attributes(RemoteVariableContainer, Generic[_ParentType]):
    """Container of attribute `RemoteVariable` for `RemoteComponent`, etc."""

    def __init__(self, *, parent: _ParentType, server: "RemoteServer") -> None:
        """Create a new instance. Must be asynchronously initialized with ``init()`` before use."""
        super().__init__(name="Attributes", ua_node=None, parent=parent, server=server)


class Identification(RemoteVariableContainer, Generic[_ParentType]):
    """Container of identification `RemoteVariable` for `RemoteComponent`, `RemoteMachine`, etc."""

    def __init__(self, *, parent: _ParentType, server: "RemoteServer") -> None:
        """Create a new instance. Must be asynchronously initialized with ``init()`` before use."""
        super().__init__(name="Identification", ua_node=None, parent=parent, server=server)


class Monitoring(RemoteVariableContainer, Generic[_ParentType]):
    """Container of monitoring `RemoteVariable` for `RemoteComponent`, `RemoteSkill`, etc."""

    def __init__(self, *, parent: _ParentType, server: "RemoteServer") -> None:
        """Create a new instance. Must be asynchronously initialized with ``init()`` before use."""
        super().__init__(name="Monitoring", ua_node=None, parent=parent, server=server)


class ParameterSet(RemoteVariableContainer, Generic[_ParentType]):
    """Container of parameter `RemoteVariable` for `RemoteComponent`, `RemoteSkill`, etc."""

    def __init__(self, *, parent: _ParentType, server: "RemoteServer") -> None:
        """Create a new instance. Must be asynchronously initialized with ``init()`` before use."""
        super().__init__(name="ParameterSet", ua_node=None, parent=parent, server=server)


class FinalResultData(RemoteVariableContainer, Generic[_ParentType]):
    """Container for final result data of `RemoteSkill` and `RemoteMethod`."""

    def __init__(self, *, parent: _ParentType, server: "RemoteServer") -> None:
        """Create a new instance. Must be asynchronously initialized with ``init()`` before use."""
        super().__init__(name="FinalResultData", ua_node=None, parent=parent, server=server)
