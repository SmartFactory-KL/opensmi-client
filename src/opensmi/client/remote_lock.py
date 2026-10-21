# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

"""The remote interface for a server-side `Lock`."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from asyncua import ua
from asyncua.common.node import Node
from asyncua.common.subscription import DataChangeNotif
from asyncua.ua.uaerrors import UaError
from opensmi.core import Signal
from opensmi.core.subscription_manager import UaDataChangeSubscriber
from opensmi.core.ua_node_util import get_children_browse_names
from typing_extensions import override

from opensmi.client.common import gather, ua_read_values, ua_unwrap
from opensmi.client.dto import RemoteLockDTO
from opensmi.client.remote_server import RemoteServer
from opensmi.client.remote_ua_object import RemoteUaObject

if TYPE_CHECKING:
    from opensmi.client.remote_component import BaseRemoteComponent


@dataclass(slots=True, frozen=True, kw_only=True)
class RemoteLockUaNodes:
    """Data class for all `RemoteLock` OPC UA nodes except the main node."""

    Locked: ua.NodeId
    LockingUser: ua.NodeId
    LockingClient: ua.NodeId
    RemainingLockTime: ua.NodeId

    # OPC UA methods
    InitLock: ua.NodeId
    BreakLock: ua.NodeId
    ExitLock: ua.NodeId
    RenewLock: ua.NodeId


@dataclass(slots=True, frozen=True, kw_only=True)
class RemoteLockState:
    """Data class for a snapshot of the state of a `RemoteLock`."""

    locked: bool
    locked_since: datetime | None
    locking_user: str
    locking_client: str
    remaining_lock_time_ms: int | None
    locked_by_us: bool


class RemoteLock(RemoteUaObject["BaseRemoteComponent"], UaDataChangeSubscriber):
    """The remote interface for a server-side `Lock`.

    **State model**

    The state properties (`locked`, `locked_since`, `locking_user`, `locking_client`, `locked_by_us`,
    `remaining_lock_time_ms`) are a local cache fed by an OPC UA data-change subscription. They are only
    eventually consistent with the server:

    - They can lag by up to one publishing interval, including right after `init_lock`, `break_lock`,
      `exit_lock` or `renew_lock` returns.
    - Nodes are notified separately, so values may briefly disagree with each other.
    - A notification queued before a `read_state` call can arrive after it and briefly revert a field.
    - `remaining_lock_time_ms` is the last reported value and is not counted down locally.

    **Intended use**

    Use the cache for displaying status and reacting to changes made by others. A successful `init_lock` or
    `break_lock` means we hold the lock; there is no need to wait for `locked_by_us`. The server enforces
    lock ownership, so a stale cache can at worst cause a rejected call, never an unauthorized one.

    Use `read_state` when the exact state is needed. It reads all nodes in one request, returns an immutable
    consistent snapshot and by default updates the cache.

    **Signals**

    `locked_changed` and `locking_user_changed` fire only when the cached value changes, from any source,
    and can occasionally flicker. `renew_due` fires while we hold the lock and the remaining time is below
    `renew_threshold` (a fraction of the maximum), at most every `renew_retry_seconds`. A spurious
    `renew_due` is harmless.
    """

    _ua_nodes: RemoteLockUaNodes
    _max_inactive_lock_time_ms: int
    _renew_retry_seconds: float
    _renew_threshold: float

    def __init__(
        self,
        *,
        parent: BaseRemoteComponent,
        server: RemoteServer,
        ua_node: Node | None = None,
        max_inactive_lock_time: int = 60_000,
        renew_threshold: float = 0.5,
        renew_retry_seconds: float = 1.0,
    ) -> None:
        """Create a new instance. Must be asynchronously initialized with ``init()`` before use.

        :param max_inactive_lock_time: Default ``MaxInactiveLockTime`` in milliseconds. Will be overridden
            if the server provides this information.
        :param renew_threshold: Fraction of ``MaxInactiveLockTime`` below which a renewal is requested (0 < x < 1).
        :param renew_retry_seconds: Minimum seconds between two `renew_due` events while still below the
            threshold (> 0).
        """
        super().__init__(name="Lock", ua_node=ua_node, parent=parent, server=server)

        self._locking_user = ""
        self._locking_client = ""
        self._locked = False
        self._locked_since: datetime | None = None
        self._remaining_lock_time_ms: int | None = None
        self._last_renew_request: float | None = None
        # validated by property setters:
        self.max_inactive_lock_time_ms = max_inactive_lock_time
        self.renew_retry_seconds = renew_retry_seconds
        self.renew_threshold = renew_threshold

        self.locked_changed = Signal[RemoteLock, bool]()
        """Callback when the locked status changed. Payload is locked status."""
        self.locking_user_changed = Signal[RemoteLock, str]()
        """Callback when a lock user changed. Payload is the new user name."""
        self.renew_due = Signal[RemoteLock, float]()
        """Callback when a lock renew is due. Payload contains the remaining lock time in milliseconds."""

    def dto(self) -> RemoteLockDTO | None:
        """Return the data transfer object."""
        if not self.is_initialized:
            return None
        return RemoteLockDTO(
            name=self.name,
            path=self.path,
            ua_node_id=self.ua_node.nodeid.to_string(),
            ua_type=self.ua_type,
            is_locked=self._locked,
            locking_user=self.locking_user,
            locking_client=self.locking_client,
            locked_since=self.locked_since,
            remaining_lock_time_ms=self.remaining_lock_time_ms,
            max_inactive_lock_time_ms=self.max_inactive_lock_time_ms,
        )

    @property
    def locked(self) -> bool:
        """Whether the corresponding machine/component is locked. Cached, see the class docstring."""
        return self._locked

    @property
    def locking_user(self) -> str:
        """Name of the locking user, empty when unlocked. Cached, see the class docstring."""
        return self._locking_user

    @property
    def locked_since(self) -> datetime | None:
        """When the lock was acquired, ``None`` when unlocked. Cached, see the class docstring.

        Taken from the server timestamp of the notification or read; falls back to local time if the server
        provides none, so treat it as approximate.
        """
        return self._locked_since

    @property
    def locking_client(self) -> str:
        """Hostname of the locking client, empty when unlocked. Cached, see the class docstring."""
        return self._locking_client

    @property
    def locked_by_us(self) -> bool:
        """Whether `locked` and `locking_user` equals the server username. Derived from cached values.

        Can lag behind the server, e.g. right after `init_lock`. Use `read_state` for an exact answer.
        """
        return self.locked and self.locking_user == self.server.username

    @property
    def remaining_lock_time_ms(self) -> int | None:
        """Remaining lock time in ms as last reported by the server, ``None`` when unlocked.

        Cached and not counted down locally. Renewal is normally driven by `renew_due`, not by polling this.
        """
        if not self.locked:
            return None
        return self._remaining_lock_time_ms

    @property
    def max_inactive_lock_time_ms(self) -> int:
        """Maximum inactive lock time in ms.

        Read once from the server during initialization (assumed constant), otherwise the default from
        `__init__`. Raised automatically if the server reports a larger remaining time.
        """
        return self._max_inactive_lock_time_ms

    @max_inactive_lock_time_ms.setter
    def max_inactive_lock_time_ms(self, value: int) -> None:
        value = int(value)
        if not value > 0:
            msg = f"max_inactive_lock_time_ms must be a number > 0, got {value!r}"
            raise ValueError(msg)
        self._max_inactive_lock_time_ms = value
        self._last_renew_request = None  # re-evaluate against the new maximum

    @property
    def renew_threshold(self) -> float:
        """Fraction of ``MaxInactiveLockTime`` below which a renewal is requested (0 < x < 1)."""
        return self._renew_threshold

    @renew_threshold.setter
    def renew_threshold(self, value: float) -> None:
        if not 0 < value < 1:
            msg = f"renew_threshold must be a number with 0 < x < 1, got {value!r}"
            raise ValueError(msg)
        self._renew_threshold = float(value)
        self._last_renew_request = None  # re-evaluate with the new threshold

    @property
    def renew_retry_seconds(self) -> float:
        """Minimum seconds between two ``renew_due`` events while still below the threshold (> 0)."""
        return self._renew_retry_seconds

    @renew_retry_seconds.setter
    def renew_retry_seconds(self, value: float) -> None:
        if not value > 0:
            msg = f"renew_retry_seconds must be a number > 0, got {value!r}"
            raise ValueError(msg)
        self._renew_retry_seconds = float(value)

    # -------------------------------------------------------------------------------------------------------

    async def init_lock(self) -> None:
        """Acquire the lock.

        On success, we hold the lock; there is no need to wait for `locked_by_us`. The cache is updated
        by the subscription and may show the old state for up to one publishing interval.

        :raises UaError: If the server rejects the call, e.g. the lock is already held or the user is not permitted.
        """
        await self.ua_node.call_method(self._ua_nodes.InitLock)

    async def break_lock(self) -> None:
        """Take over the lock from its current holder.

        On success, we hold the lock; there is no need to wait for `locked_by_us`. The cache is updated
        by the subscription and may show the previous owner for up to one publishing interval.

        :raises UaError: If the server rejects the call, e.g. the holder has higher priority or the user is
            not permitted to break locks.
        """
        await self.ua_node.call_method(self._ua_nodes.BreakLock)

    async def exit_lock(self) -> None:
        """Release the lock.

        On success, the lock is released, even if `locked` and `locked_by_us` still read ``True`` until the
        subscription catches up.

        :raises UaError: If the server rejects the call, e.g. we are not the locking user.
        """
        await self.ua_node.call_method(self._ua_nodes.ExitLock)

    async def renew_lock(self) -> None:
        """Reset the lock's inactivity timer.

        On success, we still hold the lock and the timer is reset. `remaining_lock_time_ms` stays low until
        the next notification, so another `renew_due` may fire meanwhile (throttled); renewing again is harmless.

        :raises UaError: If the server rejects the call, e.g. we are not the locking user.
        """
        await self.ua_node.call_method(self._ua_nodes.RenewLock)

    async def _ua_read_max_inactive_lock_time(self) -> None:
        try:
            ua_max_inactive_lock_time = self.server.ua_client.get_node(
                ua.NodeId(
                    Identifier=ua.Int32(6387),  # /Objects/Server/ServerCapabilities/MaxInactiveLockTime
                    NamespaceIndex=self.server.ua_get_namespace_index("http://opcfoundation.org/UA/DI/"),
                )
            )

            max_inactive_lock_time = await ua_max_inactive_lock_time.read_value()
            if isinstance(max_inactive_lock_time, (float, int)):
                self.max_inactive_lock_time_ms = int(max_inactive_lock_time)
                self.logger.info(
                    "Using server MaxInactiveLockTime",
                    max_inactive_lock_time_ms=self.max_inactive_lock_time_ms,
                )
            else:
                self.logger.warning(
                    "Could not read valid MaxInactiveLockTime, using default",
                    reason="MaxInactiveLockTime was not a float nor an int.",
                    max_inactive_lock_time=max_inactive_lock_time,
                )
        except UaError as err:
            self.logger.warning(
                "Could not read MaxInactiveLockTime, using default",
                reason=err,
                default=self.max_inactive_lock_time_ms,
            )
        except Exception as err:
            self.logger.warning(
                "Invalid MaxInactiveLockTime from server, using default",
                reason=err,
                default=self.max_inactive_lock_time_ms,
            )

    async def _browse(self) -> None:
        ua_locked: Node | None = None
        ua_locking_user: Node | None = None
        ua_locking_client: Node | None = None
        ua_remaining_lock_time: Node | None = None

        ua_init_lock: Node | None = None
        ua_break_lock: Node | None = None
        ua_exit_lock: Node | None = None
        ua_renew_lock: Node | None = None

        browse_result = await get_children_browse_names(self.ua_node)
        for child, browse_name in browse_result.items():
            match browse_name.Name:
                case "Locked":
                    ua_locked = child
                case "LockingUser":
                    ua_locking_user = child
                case "LockingClient":
                    ua_locking_client = child
                case "RemainingLockTime":
                    ua_remaining_lock_time = child
                case "InitLock":
                    ua_init_lock = child
                case "BreakLock":
                    ua_break_lock = child
                case "ExitLock":
                    ua_exit_lock = child
                case "RenewLock":
                    ua_renew_lock = child

        assert ua_locked is not None
        assert ua_locking_user is not None
        assert ua_locking_client is not None
        assert ua_remaining_lock_time is not None
        assert ua_init_lock is not None
        assert ua_break_lock is not None
        assert ua_exit_lock is not None
        assert ua_renew_lock is not None

        self._ua_nodes = RemoteLockUaNodes(
            Locked=ua_locked.nodeid,
            LockingUser=ua_locking_user.nodeid,
            LockingClient=ua_locking_client.nodeid,
            RemainingLockTime=ua_remaining_lock_time.nodeid,
            InitLock=ua_init_lock.nodeid,
            BreakLock=ua_break_lock.nodeid,
            ExitLock=ua_exit_lock.nodeid,
            RenewLock=ua_renew_lock.nodeid,
        )

    @override
    async def _init(self) -> None:
        await super()._init()

        self.init_exceptions.extend(await gather((self._browse(), self._ua_read_max_inactive_lock_time())))

        assert self._ua_nodes
        nodes_to_subscribe = [
            self.server.ua_client.get_node(self._ua_nodes.Locked),
            self.server.ua_client.get_node(self._ua_nodes.LockingUser),
            self.server.ua_client.get_node(self._ua_nodes.LockingClient),
            self.server.ua_client.get_node(self._ua_nodes.RemainingLockTime),
        ]
        await self.server.subscription_manager.subscribe_data_change(handler=self, nodes=nodes_to_subscribe)

    @property
    def ua_nodes(self) -> RemoteLockUaNodes:
        """Return all raw OPC UA nodes related to this `RemoteLock`."""
        return self._ua_nodes

    async def _check_renew_due(self) -> None:
        max_inactive_lock_time_ms = self.max_inactive_lock_time_ms
        remaining_lock_time_ms = self._remaining_lock_time_ms

        if not self.locked_by_us or remaining_lock_time_ms is None:
            self._last_renew_request = None
            return

        if remaining_lock_time_ms > max_inactive_lock_time_ms:
            self.logger.warning(
                "Remaining lock time exceeds configured maximum, raising maximum",
                remaining_lock_time_ms=remaining_lock_time_ms,
                max_inactive_lock_time_ms=max_inactive_lock_time_ms,
            )
            self.max_inactive_lock_time_ms = remaining_lock_time_ms  # setter validates, resets re-arm state
            max_inactive_lock_time_ms = self.max_inactive_lock_time_ms

        if remaining_lock_time_ms >= max_inactive_lock_time_ms * self.renew_threshold:
            self._last_renew_request = None  # re-arm
            return

        now = time.monotonic()
        if self._last_renew_request is not None and now - self._last_renew_request < self.renew_retry_seconds:
            return

        self._last_renew_request = now
        await self.renew_due.send(self, remaining_lock_time_ms)

    @override
    async def ua_on_data_change(self, node: Node, val: Any, data: DataChangeNotif) -> None:
        match node.nodeid:
            case self._ua_nodes.Locked:
                await self._apply_state(
                    locked=val,
                    locked_since=data.monitored_item.Value.ServerTimestamp if val else None,
                )
            case self._ua_nodes.LockingUser:
                await self._apply_state(locking_user=val)
            case self._ua_nodes.LockingClient:
                await self._apply_state(locking_client=val)
            case self._ua_nodes.RemainingLockTime:
                await self._apply_state(remaining_ms=val)

    async def _apply_state(
        self,
        *,
        locked: bool | None = None,
        locked_since: datetime | None = None,
        locking_user: str | None = None,
        locking_client: str | None = None,
        remaining_ms: int | None = None,
    ) -> None:
        if locking_client is not None:
            self._locking_client = locking_client

        if remaining_ms is not None:
            self._remaining_lock_time_ms = remaining_ms

        if locking_user is not None and locking_user != self._locking_user:
            self._locking_user = locking_user
            await self.locking_user_changed.send(self, locking_user)

        if locked is not None and locked != self._locked:
            self._locked = locked
            if locked:
                self._locked_since = locked_since or datetime.now(UTC)
            else:
                self._locked_since = None
            await self.locked_changed.send(self, locked)

        if remaining_ms is not None:
            await self._check_renew_due()

    async def read_state(self, *, update_cache: bool = True) -> RemoteLockState:
        """Read the current lock state from the server in a single request.

        Bypasses the cache and returns a consistent snapshot.

        :param update_cache: Also apply the snapshot to the cache, emitting signals for changes.
        :raises OpenSmiRuntimeError: If a node could not be read or returned no value.
        """
        data_values: list[ua.DataValue] = await ua_read_values(
            node_ids=(
                self._ua_nodes.Locked,
                self._ua_nodes.LockingUser,
                self._ua_nodes.LockingClient,
                self._ua_nodes.RemainingLockTime,
            ),
            ua_client=self.server.ua_client,
        )
        assert len(data_values) == 4

        locked = bool(ua_unwrap(data_values[0]))
        locked_since: datetime | None = data_values[0].ServerTimestamp or datetime.now(UTC)
        locking_user = ua_unwrap(data_values[1]) or ""
        locking_client = ua_unwrap(data_values[2]) or ""
        remaining: int | None = ua_unwrap(data_values[3])

        # Consistency: while unlocked, user/client/remaining are meaningless
        if not locked:
            locked_since = None
            locking_user = ""
            locking_client = ""
            remaining = None

        state = RemoteLockState(
            locked=locked,
            locked_since=locked_since,
            locking_user=locking_user,
            locking_client=locking_client,
            remaining_lock_time_ms=remaining if locked and remaining is not None else None,
            locked_by_us=locked and locking_user == self.server.username,
        )

        if update_cache:
            await self._apply_state(
                locked=state.locked,
                locked_since=locked_since,
                locking_user=state.locking_user,
                locking_client=state.locking_client,
                remaining_ms=state.remaining_lock_time_ms,
            )

        return state
