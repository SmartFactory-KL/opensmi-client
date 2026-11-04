# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

"""The remote interface for a server-side `UaVariable`."""

from __future__ import annotations

from datetime import datetime
from enum import IntEnum
from typing import TYPE_CHECKING, Any, cast

import structlog
from asyncua import ua
from asyncua.common.node import Node
from asyncua.common.subscription import DataChangeNotif
from asyncua.ua import (
    DataValue,
    NodeId,
    NodeIdType,
    UaStatusCodeError,
    Variant,
)
from asyncua.ua.status_codes import StatusCodes
from asyncua.ua.uaerrors import BadOutOfRange, BadUserAccessDenied
from opensmi.core import Signal
from opensmi.core.subscription_manager import UaDataChangeSubscriber
from opensmi.core.ua_node_util import get_properties, write_value
from typing_extensions import override

from opensmi.client.remote_ua_object import RemoteUaObject
from opensmi.client.sample import Sample

if TYPE_CHECKING:
    from opensmi.client.remote_server import RemoteServer
    from opensmi.client.remote_variable_container import RemoteVariableContainer

_LOGGER = structlog.getLogger("open_smi.RemoteVariable")


# def ua_value_to_simple(value: Any) -> bool | bytes | int | float | str | None:
#     """Convert given ``value`` (from OPC UA typically) to a simple JavaScript-friendly data type."""
#     if value is None:
#         return None
#     if isinstance(
#         value,
#         (
#             bool,
#             bytes,
#             int,
#             float,
#             str,
#         ),
#     ):
#         return value
#     if isinstance(value, LocalizedText):
#         return value.Text
#     if isinstance(value, NodeId):
#         return value.to_string() if not value.is_null() else None
#     _LOGGER.warning("Unsupported value type, fallback to string", type=type(value))
#     return str(value)
#
#
# def ua_value_to_dto(value: Any) -> Any | dict[str, Any]:
#     if dataclasses.is_dataclass(value):  # handle generic dataclass types used by asyncua
#         return dataclasses.asdict(value)  # type: ignore
#     return ua_value_to_simple(value)


class RemoteVariable(RemoteUaObject["RemoteVariableContainer"], UaDataChangeSubscriber):
    """The remote interface for a server-side `UaVariable`."""

    _data_type_python: type | None = None

    def __init__(
        self,
        *,
        name: str,
        ua_node: Node,
        server: RemoteServer,
        parent: RemoteVariableContainer,
        segment: str | None = None,
    ) -> None:
        """Create a new instance. Must be asynchronously initialized with ``init()`` before use."""
        super().__init__(name=name, segment=segment, ua_node=ua_node, server=server, parent=parent)

        self._valid_values: dict[int, str] | dict[str, str] = {}
        self._is_writable: bool = False
        self._sample: Sample[Any] = Sample(status=ua.StatusCode(ua.UInt32(StatusCodes.BadWaitingForInitialData)))
        self._ua_data_type: str = "UNKNOWN"
        self._ua_value_rank: int = -1  # scalar, OPC UA default
        self.unit: ua.EUInformation | None = None
        """ Unit of this variable. """
        self.range: ua.Range | None = None
        """ Range of this variable. """
        self.children: dict[str, RemoteVariable] = {}

        self.value_changed = Signal[RemoteVariable, Sample[Any]]()
        """Callback when the value or its status changed."""

    @override
    async def _init(self) -> None:
        await super()._init()

        # Read all attributes we need at the same time
        (
            data_type_data_value,
            value_data_value,
            value_rank_data_value,
            raw_user_access_level,
        ) = await self.ua_node.read_attributes(
            attrs=[
                ua.attribute_ids.AttributeIds.DataType,
                ua.attribute_ids.AttributeIds.Value,
                ua.attribute_ids.AttributeIds.ValueRank,
                ua.attribute_ids.AttributeIds.UserAccessLevel,
            ]
        )

        rank = value_rank_data_value.Value.Value if value_rank_data_value.Value is not None else None
        if isinstance(rank, int):
            self._ua_value_rank = rank
        else:
            self.logger.warning("Could not read ValueRank, assuming scalar", status=value_rank_data_value.StatusCode)

        try:
            user_access_level: set[ua.AccessLevel] = ua.AccessLevel.parse_bitfield(raw_user_access_level.Value.Value)  # pyright: ignore[reportOptionalMemberAccess]
            self._is_writable = ua.AccessLevel.CurrentWrite in user_access_level
        except Exception as err:
            self.logger.warning("Could not parse user access level", reason=err)

        node_type_node_id: NodeId | None = data_type_data_value.Value.Value  # type: ignore

        if node_type_node_id is not None and node_type_node_id.NamespaceIndex == 0:
            try:
                self._ua_data_type = ua.object_ids.ObjectIdNames[node_type_node_id.Identifier]
            except KeyError:
                _LOGGER.warning("Could not determine UA data type", node_type_node_id=node_type_node_id)

        # Get valid values if data type is an enum
        self._valid_values = {}
        if node_type_node_id is not None:
            if isinstance(value_data_value.Value.Value, NodeId):  # type: ignore
                self._valid_values[""] = "<None>"  # pyright: ignore[reportArgumentType]
                for ref in await self.ua_node.get_references(
                    ua.FourByteNodeId(ua.Int32(ua.object_ids.ObjectIds.Utilizes))
                ):
                    self._valid_values[ref.NodeId.to_string()] = ref.DisplayName.Text
            elif (
                node_type_node_id.NamespaceIndex != 0
            ):  # not OPC UA namespace -> custom type  # TODO what about standard enums?
                ua_type = self.server.ua_client.get_node(node_type_node_id)
                ua_type_browse_name = await ua_type.read_browse_name()
                self._ua_data_type = ua_type_browse_name.Name
                try:
                    self._data_type_python = self.server.custom_type_definitions[ua_type_browse_name.Name]
                except KeyError:
                    self.logger.warning(
                        "Could not find Python data type",
                        ua_data_type_browse_name=ua_type_browse_name,
                        ua_data_type_node_id=node_type_node_id.to_string(),
                    )
        else:
            self.logger.warning("Node has no valid data type!")

        # handle properties
        properties = await get_properties(self.ua_node, logger=self.logger)
        self.unit = properties.unit
        self.range = properties.range

        await self.update_from_data_value(value_data_value)

        # done later, batched
        # await self.server.subscription_manager.subscribe_data_change(self, self.ua_node)

    @property
    def is_writable(self) -> bool:
        """Whether this variable is writable or read-only.

        Note however, that this is separate from the current access rights of the user.
        """
        return self._is_writable

    def _process_value(self, value: Variant | None) -> Any:
        if value is None or (isinstance(value.Value, NodeId) and value.Value.is_null()):
            return None

        # enums
        if self._data_type_python and issubclass(self._data_type_python, IntEnum):
            try:
                return self._data_type_python(value.Value)
            except Exception as err:
                self.logger.warning("Could not process invalid enum value", reason=err, value=value.Value)
            return None

        # node id references
        if len(self.valid_values) > 0 and isinstance(value.Value, (str, int)):
            try:
                return self.valid_values[value.Value]  # pyright: ignore[reportArgumentType]
            except KeyError:
                self._logger.warning("Tried to match non-existent definition", value=value.Value)
                return f"INVALID ENUM VALUE: {value.Value}"
        else:
            return value.Value

    @property
    def sample(self) -> Sample[Any]:
        """Cached sample of this variable: value, status and timestamps.

        Has the status ``BadWaitingForInitialData`` until the first value was read or received.
        """
        return self._sample

    @property
    def value(self) -> Any:
        """Cached Value of this variable."""
        return self._sample.value

    @property
    def raw_value(self) -> Variant:
        """Return the raw value as an OPC UA Variant."""
        return self._sample.variant if self._sample.variant is not None else ua.Variant()

    @property
    def is_value_node_id(self) -> bool:
        """Return ``True`` if the value of this RemoteVariable is a not null Node ID."""
        return isinstance(self.raw_value.Value, NodeId) and not self.raw_value.Value.is_null()

    async def read_sample(self, *, update_cache: bool = False) -> Sample[Any]:
        """Read the actual sample from the remote server, not the cached local one."""
        data_value = await self.ua_node.read_data_value(raise_on_bad_status=False)
        if update_cache:
            await self.update_from_data_value(data_value)
        return Sample.from_data_value(data_value, self._process_value)

    async def read_value(self, *, update_cache: bool = False) -> Any:
        """Read the actual value from the remote server, not the cached local one."""
        data_value = await self.ua_node.read_data_value()
        if update_cache:
            await self.update_from_data_value(data_value)
        return self._process_value(data_value.Value)

    async def read_raw_value(self) -> Variant:
        """Read the actual raw value from the remote server."""
        data_value = await self.ua_node.read_data_value()
        return data_value.Value  # pyright: ignore[reportReturnType]

    async def read_resolved_value(self) -> Any:
        """Read the resolved value of this variable. Fall back to normal value if there is nothing to resolve.

        For example, if this variable value is a node id, resolve it to the display name of the target node.
        If the display name is not readable, fall back to the browse name. If that is also not readable, return the
        last part of the string identifier of the node.
        """
        if self.is_value_node_id:
            target_node = self.server.ua_client.get_node(self.raw_value.Value)
            try:
                display_name = await target_node.read_display_name()
                return display_name.Text
            except ua.UaError:
                self._logger.warning("Could not read the display name!", node_id=target_node.nodeid.to_string())
                try:
                    browse_name = await target_node.read_browse_name()
                    return browse_name.Name
                except ua.UaError:
                    self._logger.warning("Could not read the browse name!", node_id=target_node.nodeid.to_string())
                    if target_node.nodeid.NodeIdType == NodeIdType.String:
                        identifier = cast(str, target_node.nodeid.Identifier)
                        return identifier.split(".")[-1]

        return await self.read_value()  # fallback

    @property
    def valid_values(self) -> dict[int, str] | dict[str, str]:
        """Valid values of this remote variable in dictionary form.

        Used for e.g. selection dropdown in front-end.
        """
        if self._data_type_python and issubclass(self._data_type_python, IntEnum):
            return {field.value: field.name for field in self._data_type_python}

        return self._valid_values

    @property
    def timestamp(self) -> datetime | None:
        """Timestamp of the cached sample: source timestamp, falling back to the server timestamp."""
        return self._sample.timestamp

    @property
    def ua_data_type(self) -> str:
        """Internal OPC UA data type."""
        return self._ua_data_type

    @property
    def ua_value_rank(self) -> int:
        """Internal OPC UA value rank (-1 for Scalar, 0 for 1 or more, >=1 exact dimension)."""
        return self._ua_value_rank

    async def read_history(
        self,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        num_values: int = 0,
        return_bounds: bool = True,
    ) -> list[Sample[Any]]:
        """Provide requested (default=all) historic samples of this variable.

        :param start_time: Start timestamp in UTC for the first data point of the period if specified.
        :param end_time: End timestamp in UTC for the last data point of the period if specified.
        :param num_values: Maximum number of values returned. 0 = No maximum.
        :param return_bounds: Include the bounding values?
        """
        return [
            Sample.from_data_value(entry, self._process_value)
            for entry in await self.ua_node.read_raw_history(
                starttime=start_time, endtime=end_time, numvalues=num_values, return_bounds=return_bounds
            )
        ]

    async def update_from_data_value(self, value: DataValue | DataChangeNotif | None) -> None:
        """Update the cached sample from given data value or subscription callback data.

        Sends `value_changed` only if the value or its status changed, like the OPC UA default data change trigger.
        """
        if value is None:
            return
        if isinstance(value, DataChangeNotif):
            value = value.monitored_item.Value

        assert isinstance(value, DataValue)

        old_sample = self._sample
        self._sample = Sample.from_data_value(value, self._process_value)

        if self._sample.variant == old_sample.variant and self._sample.status == old_sample.status:
            return
        await self.value_changed.send(self, self._sample)

    async def write_value(self, value: Any) -> None:
        """Try to directly write the given value to the server.

        Might fail if variable is not writable or user has currently no rights to write the variable.
        """
        if not self.is_writable:
            msg = f"RemoteVariable '{self.name}' is not writable!"
            raise RuntimeError(msg)

        variant_type = value.VariantType if isinstance(value, ua.Variant) else self.raw_value.VariantType

        try:
            await write_value(self.ua_node, value, variant_type=variant_type)
        except (BadUserAccessDenied, BadOutOfRange):
            raise
        except UaStatusCodeError:
            try:
                assert isinstance(value, str)
                index = list(self.valid_values.values()).index(value)
                # enums always start with 0 -> key should be the index...
                # but we are not only dealing with enums
                key = list(self.valid_values.keys())[index]
                await write_value(self.ua_node, key, variant_type=variant_type)
            except Exception as err:
                msg = f"{value} is not a valid value (valid are: {self.valid_values}!"
                raise RuntimeError(msg) from err

    @override
    async def ua_on_data_change(self, node: Node, val: Any, data: DataChangeNotif) -> None:
        await self.update_from_data_value(data)

    def __str__(self) -> str:
        """Return string representation of this variable."""
        ret_string = str(self.value)
        if self.unit is not None:
            ret_string += " " + (self.unit.DisplayName.Text or "<None>")
        if self.range is not None:
            ret_string += f" (Low: {self.range.Low}; High: {self.range.High})"

        return ret_string
