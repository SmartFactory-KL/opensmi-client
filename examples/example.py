# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: CC0-1.0

"""This example connects to the local dummy server using the "production" config, started separately (run_dummy.py).

First, it sets the machine from the cold start up (if required) and then executes a skill to show how it works.
"""

import asyncio

from opensmi.core import SkillState

from opensmi.client import RemoteServer, RemoteSkill, Sample


async def skill_state_update(skill: RemoteSkill, state: Sample[SkillState]) -> None:
    print(f"Skill `{skill.name}` now in state `{skill.current_state.name}` ({state.quality.name})")


async def main():

    # remember: do not commit the actual password to version control...
    async with RemoteServer("opc.tcp://localhost:4843/", username="operator", password="operator") as server:
        machine = server.machines["DummyMachine"]

        for skill_name, skill in machine.skill_set.items():  # iterate through available skills as demonstration
            print(f"Skill '{skill_name}' is in state '{skill.current_state.name}'")
            skill.state_changed.connect(skill_state_update)  # get notified of skill state changes

        # Step 1: acquire lock the machine
        assert machine.lock is not None
        await machine.lock.init_lock()

        # Step 2: Reset & then start the StartupSkill if required
        startup_skill = machine.skill_set["StartupSkill"]

        if startup_skill.current_state != SkillState.RUNNING:
            if startup_skill.current_state != SkillState.READY:
                await startup_skill.reset(wait=True)
            await startup_skill.start(wait=True)

        # Step 3: Machine should be ready now, use it :)
        skill = machine.skill_set["DummySkill"]
        print("parameters before:", await skill.parameter_set.read_all())
        await skill.parameter_set.write_all({"x": 5, "y": 42})
        await skill.start(wait=True)
        print("results:", await skill.final_result_data.read_all())
        await skill.reset(wait=True)  # reset after getting the results!


if __name__ == "__main__":
    asyncio.run(main())
