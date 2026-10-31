# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: CC0-1.0

"""Connect to a server using a security policy."""

import asyncio
from pprint import pprint

from asyncua.ua import SecurityPolicyType
from opensmi.core import LogFormat, setup_logging

from opensmi.client import RemoteServer


async def main() -> None:

    # remember: do not commit the actual password to version control...
    async with RemoteServer(
        "opc.tcp://localhost:4843/",
        username="visitor",
        password="visitor",
        security_policy=SecurityPolicyType.Aes256Sha256RsaPss_SignAndEncrypt,
    ) as server:
        for machine in server.machines.values():
            pprint({"machine": machine.name, "state": machine.current_state})


if __name__ == "__main__":
    setup_logging(log_min_level="INFO", log_format=LogFormat.KEY_VALUE)
    asyncio.run(main())
