# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

from unittest.mock import AsyncMock, MagicMock

import pytest
from asyncua import ua

from opensmi.client.remote_lock import RemoteLock, RemoteLockUaNodes

# NodeId of an InitLock method in the DI nodeset; the mock accepts any NodeId.
INIT_LOCK = ua.NodeId(6166, 2)


def _lock() -> RemoteLock:
    """Bare lock without OPC UA connection, only with what the method calls need."""
    lock = RemoteLock.__new__(RemoteLock)
    lock._ua_node = MagicMock(call_method=AsyncMock())
    lock._ua_nodes = RemoteLockUaNodes(
        Locked=ua.NodeId(1, 2),
        LockingUser=ua.NodeId(2, 2),
        LockingClient=ua.NodeId(3, 2),
        RemainingLockTime=ua.NodeId(4, 2),
        InitLock=INIT_LOCK,
        BreakLock=ua.NodeId(5, 2),
        ExitLock=ua.NodeId(6, 2),
        RenewLock=ua.NodeId(7, 2),
    )
    return lock


@pytest.mark.asyncio
async def test_init_lock_sends_the_context():
    """``InitLock`` has the input argument ``Context``; a server with asyncua 2.2.0 rejects a call without it."""
    lock = _lock()
    await lock.init_lock("changeover")
    lock.ua_node.call_method.assert_awaited_once_with(INIT_LOCK, ua.Variant("changeover", ua.VariantType.String))


@pytest.mark.asyncio
async def test_init_lock_sends_an_empty_context_by_default():
    lock = _lock()
    await lock.init_lock()
    lock.ua_node.call_method.assert_awaited_once_with(INIT_LOCK, ua.Variant("", ua.VariantType.String))
