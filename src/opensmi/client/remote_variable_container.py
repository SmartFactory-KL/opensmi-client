# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

"""Various containers for `RemoteVariable`. The containers themselves are `RemoteUaObject`."""

from collections.abc import Awaitable, Callable, Iterator, Mapping
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from asyncua import ua
from asyncua.common.node import Node
from typing_extensions import override

from opensmi.client.common import gather
from opensmi.client.remote_ua_object import RemoteUaObject
from opensmi.client.remote_variable import RemoteVariable

if TYPE_CHECKING:
    from opensmi.client.remote_server import RemoteServer

_ParentType = TypeVar("_ParentType", bound="RemoteUaObject")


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
        """Discover our remote variables; variables owned by another container are attached as aliases later."""
        tasks: list[Awaitable] = []
        for child in await self._browse_owned_children(self.ua_node, nodeclassmask=ua.NodeClass.Variable):
            if child.owned:
                tasks.append(self._browse_variable(child.node, child.name, child.segment))
            else:
                self.server._add_pending_alias(  # noqa: SLF001
                    self.path / child.segment, child.node.nodeid, self._attach(child.segment)
                )

        self.init_exceptions.extend(await gather(tasks))

    def _attach(self, segment: str) -> Callable[[RemoteUaObject], None]:
        """Return a function listing a variable owned by another container here, under ``segment``."""

        def attach(variable: RemoteUaObject) -> None:
            assert isinstance(variable, RemoteVariable)
            self._variables[segment] = variable

        return attach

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
