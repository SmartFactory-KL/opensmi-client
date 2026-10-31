# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

"""Client specific errors."""

from opensmi.core.errors import OpenSmiError


class UnknownStateError(OpenSmiError, ValueError):
    """Raised when the server reports a state value that does not match any known state."""
