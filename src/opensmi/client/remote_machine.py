# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

"""The remote interface for a server-side `BaseMachine`."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Iterable
from typing import TYPE_CHECKING

from asyncua import ua
from asyncua.common.node import Node
from typing_extensions import override

from opensmi.client.browse import BrowseFeature, BrowseRule
from opensmi.client.common import gather
from opensmi.client.remote_component import BaseRemoteComponent
from opensmi.client.remote_ua_object import RemoteUaObject
from opensmi.client.remote_user import RemoteUser

if TYPE_CHECKING:
    from opensmi.client.remote_lock import RemoteLock
    from opensmi.client.remote_server import RemoteServer


class RemoteMachine(BaseRemoteComponent):
    """The remote interface for a server-side `BaseMachine`."""

    def __init__(
        self,
        *,
        name: str,
        ua_node: Node,
        server: RemoteServer,
        browse_rules: Iterable[BrowseRule] | None = None,
        segment: str | None = None,
    ) -> None:
        """Create a new instance. Must be asynchronously initialized with ``init()`` before use."""
        super().__init__(
            name=name,
            segment=segment,
            ua_node=ua_node,
            server=server,
            browse_rules=browse_rules,
            parent=None,  # pyright: ignore[reportArgumentType]
        )

        self._users: list[RemoteUser] = []

    @property
    def lock(self) -> RemoteLock:
        """Return the remote lock instance. Is mandatory for machines."""
        assert self._lock is not None
        return self._lock

    @property
    def users(self) -> list[RemoteUser]:
        """Users provided by this remote machine. Might be empty if not browsed or not supported by the server."""
        return self._users

    async def _browse_users(self, ua_node: Node) -> None:
        """Browse the users; users owned by another machine's ``Users`` are attached as aliases later."""
        tasks: list[Awaitable] = []
        for child in await self._browse_owned_children(ua_node, nodeclassmask=ua.NodeClass.Object):
            if child.owned:
                user = RemoteUser(
                    name=child.name, segment=child.segment, ua_node=child.node, parent=self, server=self.server
                )
                tasks.append(user.init())
                tasks.append(user.ua_read_type())
                self._users.append(user)
            else:
                self.server._add_pending_alias(  # noqa: SLF001
                    self.path / "Users" / child.segment, child.node.nodeid, self._attach_user
                )

        self.init_exceptions.extend(await gather(tasks))

    def _attach_user(self, user: RemoteUaObject) -> None:
        """List a user owned by another machine here."""
        assert isinstance(user, RemoteUser)
        self._users.append(user)

    @override
    async def _init_machinery_building_blocks_handle_node(
        self,
        ua_node: Node,
        browse_name: ua.QualifiedName,
        evaluated_browse_features: BrowseFeature,
    ) -> bool:

        if browse_name.Name == "Users":
            if BrowseFeature.USERS in evaluated_browse_features:
                await self._browse_users(ua_node)
            else:
                self.logger.info("Skipped browsing users...")
            return True

        return False
