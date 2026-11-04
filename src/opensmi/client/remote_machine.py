# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

"""The remote interface for a server-side `BaseMachine`."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from asyncua.common.node import Node

from opensmi.client.browse import BrowseRule
from opensmi.client.remote_component import BaseRemoteComponent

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

    @property
    def lock(self) -> RemoteLock:
        """Return the remote lock instance. Is mandatory for machines."""
        assert self._lock is not None
        return self._lock
