# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

"""Base class for remote UA objects."""

from abc import abstractmethod
from collections.abc import AsyncGenerator, Iterable, Mapping
from typing import TYPE_CHECKING, Generic, TypeVar, cast

from asyncua import ua
from asyncua.common.node import Node
from opensmi.core.base_ua_object import BaseUaObject
from opensmi.core.lifecycle_mixin import LifecycleMixin, lifecycle
from opensmi.core.paths import unique_segments
from opensmi.core.ua_node_util import get_type_definition

from opensmi.client.browse import DEFAULT_BROWSE_RULE, BrowseRule

if TYPE_CHECKING:
    from opensmi.client.remote_server import RemoteServer

_ParentType = TypeVar("_ParentType", bound="RemoteUaObject | None")


class RemoteUaObject(BaseUaObject["RemoteServer"], LifecycleMixin, Generic[_ParentType]):
    """Base class for remote UA objects."""

    _browse_rules: tuple[BrowseRule, ...]

    def __init__(
        self,
        *,
        name: str | ua.LocalizedText,
        ua_node: Node | None,
        parent: _ParentType,
        server: "RemoteServer",
        segment: str | None = None,
        browse_rules: Iterable[BrowseRule] | None = None,
        ua_type: str | None = None,
        **kwargs,
    ) -> None:
        """Create a new instance. Must be asynchronously initialized with ``init()`` before use.

        :param segment: Last segment of the path, unique among the siblings (from ``_unique_segments()``); defaults to
            the sanitized ``name``.
        """
        if isinstance(name, ua.LocalizedText):
            name = str(name.Text)
        self._parent = parent
        super().__init__(name=name, segment=segment, server=server, **kwargs)
        self._logger = self.logger.bind(path=str(self.path))  # pyright: ignore[reportAttributeAccessIssue]

        if ua_node:  # lock & remote variable container don't have these from the get-go
            self.ua_node = ua_node

        self._ua_type: str = ua_type or "UNKNOWN"

        if browse_rules is None:
            self._browse_rules = (DEFAULT_BROWSE_RULE,)
        else:
            self._browse_rules = tuple(browse_rules)

        self.init_exceptions: list[Exception] = []
        """EXPERIMENTAL! List of collected exceptions that where not raised during initialization."""

    @property
    def browse_rules(self) -> tuple[BrowseRule, ...]:
        """Browse rules for automatically recursively browsing the remote server."""
        return self._browse_rules

    @abstractmethod
    async def _init(self) -> None:
        pass

    async def _shutdown(self) -> None:
        pass

    @lifecycle
    async def lifecycle_object(self) -> AsyncGenerator[None]:
        """Lifecycle of the object."""
        await self._init()
        yield
        await self._shutdown()

    @property
    def parent(self) -> _ParentType:
        """Return the parent remote UA object."""
        return cast(_ParentType, self._parent)

    @parent.setter
    def parent(self, parent: BaseUaObject["RemoteServer"]) -> None:
        assert isinstance(parent, RemoteUaObject), "No valid parent given, must be at least an RemoteUaObject!"
        self._set_parent(parent)

    def _unique_segments(self, children: Mapping[Node, ua.QualifiedName]) -> dict[Node, str]:
        """Return a unique path segment for each child node, from its browse name (`unique_segments()`)."""
        by_node_id = {self.server.ua_to_node_id_definition(node.nodeid): node for node in children}
        segments = unique_segments((node_id, children[node].Name or "") for node_id, node in by_node_id.items())
        return {by_node_id[node_id]: segment for node_id, segment in segments.items()}

    async def ua_read_type(self) -> str:
        """Read the OPC UA type, resolved from node ID browse name."""
        self._ua_type = await get_type_definition(self.ua_node)
        return self._ua_type

    @property
    def ua_type(self) -> str:
        """OPC UA type, resolved from node ID browse name."""
        return self._ua_type
