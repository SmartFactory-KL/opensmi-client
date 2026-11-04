# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

"""Base class for remote UA objects."""

from abc import abstractmethod
from collections.abc import AsyncGenerator, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Generic, TypeVar, cast

from asyncua import ua
from asyncua.common.node import Node
from asyncua.ua.object_ids import ObjectIds
from opensmi.core.base_ua_object import BaseUaObject
from opensmi.core.lifecycle_mixin import LifecycleMixin, lifecycle
from opensmi.core.paths import node_id_order, unique_segments
from opensmi.core.ua_node_util import get_type_definition

from opensmi.client.browse import DEFAULT_BROWSE_RULE, BrowseRule

if TYPE_CHECKING:
    from opensmi.client.remote_server import RemoteServer

_ParentType = TypeVar("_ParentType", bound="RemoteUaObject | None")


def plain_node_id(node_id: ua.NodeId) -> ua.NodeId:
    """Return a plain `ua.NodeId` for a (possibly expanded) one, usable as key of the server's object table."""
    return ua.NodeId(Identifier=node_id.Identifier, NamespaceIndex=node_id.NamespaceIndex)


@dataclass(frozen=True, slots=True)
class _OwnedChild:
    """A child found by `RemoteUaObject._browse_owned_children()`."""

    node: Node
    name: str
    segment: str
    owned: bool
    """Whether the browsed node owns it; otherwise it is only listed there, as an alias."""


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

    async def _browse_owned_children(self, ua_node: Node, *, nodeclassmask: ua.NodeClass) -> list[_OwnedChild]:
        """Browse the children of ``ua_node`` (e.g. variables of a group, users of a ``Users`` folder).

        A child listed in several places belongs to the one referencing it with ``HasComponent``; places referencing it
        with ``Organizes`` only list it, as an alias. Only reference types decide, NodeIds are never interpreted. If
        several places reference it with ``HasComponent``, nothing decides: the first in NodeId order owns it, with a
        warning.
        """
        references = await ua_node.get_references(
            refs=ObjectIds.HierarchicalReferences,
            direction=ua.BrowseDirection.Forward,
            nodeclassmask=nodeclassmask,
            includesubtypes=True,
        )
        to_definition = self.server.ua_to_node_id_definition
        segments = unique_segments((to_definition(ref.NodeId), ref.BrowseName.Name or "") for ref in references)
        organized = ua.NodeId(ua.Int32(ObjectIds.Organizes))
        candidates = [plain_node_id(ref.NodeId) for ref in references if ref.ReferenceTypeId != organized]
        owners = await self._ambiguous_owners(candidates)

        children: list[_OwnedChild] = []
        for ref in references:
            node_id = plain_node_id(ref.NodeId)
            segment = segments[to_definition(ref.NodeId)]
            owned = node_id in candidates and owners.get(node_id, ua_node.nodeid) == ua_node.nodeid
            if owned and node_id in owners:
                self.logger.warning(
                    "Node has several owners (HasComponent), chose the first in NodeId order",
                    path=str(self.path / segment),
                    node_id=node_id.to_string(),
                )
            children.append(
                _OwnedChild(self.server.ua_client.get_node(node_id), ref.BrowseName.Name or "", segment, owned)
            )
        return children

    async def _ambiguous_owners(self, node_ids: list[ua.NodeId]) -> dict[ua.NodeId, ua.NodeId]:
        """Return the owner of each node that more than one node references with ``HasComponent``.

        One batched inverse browse for all ``node_ids``; the owner is the first in NodeId order.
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
            parents = [plain_node_id(ref.NodeId) for ref in result.References]
            if len(parents) > 1:
                owners[node_id] = min(parents, key=lambda parent: node_id_order(to_definition(parent)))
        return owners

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
