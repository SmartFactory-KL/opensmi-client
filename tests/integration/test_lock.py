# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

"""Locking a machine of a real opensmi-server (see conftest.py)."""

from __future__ import annotations

import pytest

from opensmi.client import RemoteServer

pytestmark = pytest.mark.asyncio(loop_scope="module")


async def test_init_lock_takes_the_lock(opensmi_server, client: RemoteServer) -> None:
    """`init_lock`, called as in the quick start, takes the lock.

    It sends the ``Context`` argument of ``InitLock``; a server with asyncua 2.2.0 rejects the call without it.
    """
    _, machine, _ = opensmi_server
    lock = client.machines["M1"].lock
    assert lock is not None
    assert machine.lock.locking_user is None

    await lock.init_lock()
    try:
        assert machine.lock.locking_user is not None
        assert machine.lock.locking_user.name == client.username
    finally:
        await lock.exit_lock()
    assert machine.lock.locking_user is None
