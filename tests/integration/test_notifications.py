# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

"""Notification events from a real opensmi-server (see conftest.py)."""

from __future__ import annotations

import asyncio

import pytest

from opensmi.client import RemoteServer
from opensmi.client.remote_component import BaseRemoteComponent, NotificationEvent

pytestmark = pytest.mark.asyncio(loop_scope="module")


async def test_notifications_reach_the_machine(opensmi_server, client: RemoteServer) -> None:
    """Events are routed by monitored item, also when their ``SourceNode`` is not the subscribed Notification node.

    opensmi-server sets ``SourceNode`` to the machine, or to the object that logged the message (here a component
    that forwards its messages to the machine).
    """
    _, machine, _ = opensmi_server
    received: list[NotificationEvent] = []

    async def on_notification(_: BaseRemoteComponent, notification: NotificationEvent) -> None:
        received.append(notification)

    remote_machine = client.machines["M1"]
    remote_machine.notification_received.connect(on_notification)
    try:
        await machine.ua_log_info("from the machine", severity=10)
        await machine.components["Gripper"].ua_log_error("from the gripper", code="E42")
        async with asyncio.timeout(5):
            while len(received) < 2:  # noqa: ASYNC110
                await asyncio.sleep(0.05)
    finally:
        remote_machine.notification_received.disconnect(on_notification)

    assert received == [
        NotificationEvent(message="from the machine", severity=10, error_code=""),
        NotificationEvent(message="from the gripper", severity=999, error_code="E42"),
    ]
