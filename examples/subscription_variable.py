# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: CC0-1.0

import asyncio

from opensmi.client import RemoteServer, RemoteVariable, Sample


async def main():
    async def on_value_changed(var: RemoteVariable, sample: Sample) -> None:
        print(f"new value: {var.path} = {sample.value} ({sample.quality.name} at {sample.timestamp})")

    # remember: do not commit the actual password to version control...
    async with RemoteServer("opc.tcp://localhost:4843/", username="visitor", password="visitor") as server:
        machine = server.machines["DummyMachine"]

        for var in machine.components["DummyComponent"].monitoring:
            var.value_changed.connect(on_value_changed)

        await asyncio.sleep(120)


if __name__ == "__main__":
    asyncio.run(main())
