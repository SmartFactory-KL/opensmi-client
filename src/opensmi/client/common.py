# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

"""Common helpers for the client."""

import asyncio
from collections.abc import Awaitable, Iterable
from typing import Any

from asyncua import ua
from asyncua.client.client import Client
from opensmi.core.errors import OpenSmiRuntimeError


async def gather(
    tasks: Iterable[Awaitable],
) -> list[Exception]:
    """Run given ``tasks`` and return all failures.

    ``ConnectionError``, ``TimeoutError`` and any ``BaseException`` will be raised.
    """
    results = await asyncio.gather(*tasks, return_exceptions=True)
    failures: list[Exception] = []
    for result in results:
        if isinstance(result, (ConnectionError, TimeoutError)):
            raise result
        if isinstance(result, Exception):
            failures.append(result)
        elif isinstance(result, BaseException):  # CancelledError, KeyboardInterrupt, SystemExit
            raise result

    return failures


def ua_unwrap(data_value: ua.DataValue) -> Any:
    """Raise on a bad status code, otherwise return the plain Python value of the variant.

    :raises OpenSmiRuntimeError: If a node could not be read or returned no value.
    """
    if data_value.StatusCode and not data_value.StatusCode.is_good():
        msg = f"Server returned bad status code: {data_value.StatusCode}"
        raise OpenSmiRuntimeError(msg)
    variant: ua.Variant | None = data_value.Value
    if variant is None:
        msg = "Server returned no value"
        raise OpenSmiRuntimeError(msg)
    return variant.Value


async def ua_read_values(node_ids: Iterable[ua.NodeId], *, ua_client: Client) -> list[ua.DataValue]:
    """Batch read all values for given node ids."""
    return await ua_client.uaclient.read_attributes(
        nodeids=node_ids,  # pyright: ignore[reportArgumentType]
        attr=ua.attribute_ids.AttributeIds.Value,
    )
