# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

"""The remote interface for a server-side `Resource`."""

from __future__ import annotations

from typing import ClassVar

from opensmi.client.remote_component import BaseRemoteComponent


class RemoteResource(BaseRemoteComponent):
    """The remote interface for a server-side `Resource`."""

    _folder: ClassVar[str | None] = "Resources"
