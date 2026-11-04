# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

"""The remote interface for a server-side `BaseMethod`."""

from __future__ import annotations

from collections.abc import Awaitable, Mapping
from typing import Any, ClassVar

from asyncua import ua
from asyncua.common.node import Node
from typing_extensions import override

from opensmi.client.remote_callable import RemoteCallable


class RemoteMethod(RemoteCallable):
    """The remote interface for a server-side `BaseMethod`."""

    _folder: ClassVar[str | None] = "MethodSet"

    _ua_call: ua.NodeId

    @override
    def _init_handle_node(self, ua_node: Node, browse_name: ua.QualifiedName) -> list[Awaitable]:
        match browse_name.Name:
            case "Call":
                assert isinstance(ua_node.nodeid, ua.NodeId)
                self._ua_call = ua_node.nodeid
            case _:
                self.logger.debug("Found unsupported UA node in method", ua_node=ua_node, browse_name=browse_name)
        return []

    async def call(self) -> Mapping[str, Any]:
        """Call the remote method and return the final result data.

        User is responsible for handling any errors.
        """
        await self.ua_node.call_method(self._ua_call)
        return await self.final_result_data.read_all()
