# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

"""A single OPC UA value with its status and timestamps, easier to use than `asyncua.ua.DataValue`."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum, auto
from typing import Any, Generic, TypeVar

from asyncua import ua

T = TypeVar("T")


class Quality(Enum):
    """Quality of a `Sample`, derived from the severity of its OPC UA status code."""

    GOOD = auto()
    UNCERTAIN = auto()
    BAD = auto()


def _variant_value(variant: ua.Variant) -> Any:
    return variant.Value


@dataclass(slots=True, frozen=True, kw_only=True)
class Sample(Generic[T]):
    """A single OPC UA value with its status and timestamps."""

    value: T | None = None
    """Python native value. Is ``None`` if there is no value, e.g. for bad samples."""
    variant: ua.Variant | None = None
    """Raw OPC UA value. Is ``None`` if there is no value (also for an OPC UA ``Null`` variant)."""
    status: ua.StatusCode = field(default_factory=lambda: ua.StatusCode())
    """Raw OPC UA status code. Defaults to ``Good``, like a missing status code in OPC UA."""
    source_timestamp: datetime | None = None
    """Timestamp of the value at its source, if provided by the server."""
    server_timestamp: datetime | None = None
    """Timestamp the server received the value, if provided by the server."""

    @property
    def quality(self) -> Quality:
        """Quality derived from the status code."""
        if self.status.is_good():
            return Quality.GOOD
        if self.status.is_uncertain():
            return Quality.UNCERTAIN
        return Quality.BAD

    @property
    def timestamp(self) -> datetime | None:
        """Source timestamp, falling back to the server timestamp."""
        return self.source_timestamp or self.server_timestamp

    @classmethod
    def from_data_value(
        cls,
        data_value: ua.DataValue,
        convert: Callable[[ua.Variant], T | None] = _variant_value,
    ) -> Sample[T]:
        """Create a sample from an OPC UA data value.

        :param convert: Converts the raw variant into the Python native value. Not called without a variant.
        """
        variant = data_value.Value
        if variant is not None and variant.VariantType == ua.VariantType.Null:
            variant = None  # asyncua represents a missing value as Null variant
        return cls(
            value=convert(variant) if variant is not None else None,
            variant=variant,
            status=data_value.StatusCode if data_value.StatusCode is not None else ua.StatusCode(),
            source_timestamp=data_value.SourceTimestamp,
            server_timestamp=data_value.ServerTimestamp,
        )
