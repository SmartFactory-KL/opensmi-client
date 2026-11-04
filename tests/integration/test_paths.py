# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

"""Paths, resolving and browse rules against a real opensmi-server (see conftest.py)."""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
import pytest_asyncio
from structlog.testing import capture_logs

from opensmi.client import ObjectPath, RemoteServer, RemoteSkill, RemoteSkillCheck, RemoteVariable
from opensmi.client.browse import (
    BrowseFeature,
    browse_when,
    match_all,
    match_glob,
    match_path,
    match_path_prefix,
)

pytestmark = pytest.mark.asyncio(loop_scope="module")

EVERYTHING_BUT_SKILLS = ~BrowseFeature(0) & ~BrowseFeature.SKILL_SET


# --------------------------------------------------------------------------- paths follow the OpenSMI folders


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("/M1", "RemoteMachine"),
        ("/M1/Components/Gripper", "RemoteComponent"),
        ("/M1/Components/Gripper/Components/Finger", "RemoteComponent"),
        ("/M1/Components/Gripper/SkillSet/Grip", "RemoteSkill"),
        ("/M1/Resources/Battery", "RemoteResource"),
        ("/M1/SkillSet/Pick", "RemoteSkill"),
        ("/M1/SkillSet/Pick/FeasibilityCheck", "RemoteSkillCheck"),
        ("/M1/SkillSet/Pick/PreconditionCheck", "RemoteSkillCheck"),
        ("/M1/SkillSet/Pick/ParameterSet/Speed", "RemoteVariable"),
        ("/M1/MethodSet/Home", "RemoteMethod"),
        ("/M1/MethodSet/Pick", "RemoteMethod"),
        ("/M1/Lock", "RemoteLock"),
        ("/Users/developer", "RemoteUser"),
        ("/M1/Identification/SerialNumber", "RemoteVariable"),
    ],
)
async def test_paths_follow_opensmi_folders(client, path, kind):
    obj = client.resolve(path)

    assert type(obj).__name__ == kind
    assert obj.path == ObjectPath.parse(path)


async def test_skill_and_method_with_same_name_have_different_paths(client):
    skill = client.resolve("/M1/SkillSet/Pick")
    method = client.resolve("/M1/MethodSet/Pick")

    assert skill is not method
    assert skill.name == method.name == "Pick"


async def test_checks_lie_below_their_skill(client):
    machine = client.machines["M1"]
    skill = machine.skill_set["Pick"]
    check = machine.feasibility_check_set["Pick"]

    assert isinstance(check, RemoteSkillCheck)
    assert check.name == check.path.name == "FeasibilityCheck"
    assert check.skill is skill
    assert check.path == skill.path / "FeasibilityCheck"
    assert machine.precondition_check_set["Pick"].path == skill.path / "PreconditionCheck"


async def test_server_path_is_the_root(client):
    assert client.path == ObjectPath()


# --------------------------------------------------------------------------- unique segments


async def test_names_from_other_servers_are_sanitized_and_suffixed(client):
    monitoring = client.machines["M1"].monitoring

    assert sorted(monitoring._variables) == ["Force", "Pick_Place", "Shared", "Temperature", "Temperature_2", "_"]
    assert monitoring["Pick_Place"].name == "Pick/Place"
    assert monitoring["_"].name == ""


async def test_suffix_goes_to_the_later_node_id(client):
    monitoring = client.machines["M1"].monitoring

    # same browse name, different namespaces: NodeId order decides, by namespace URI first
    plain, suffixed = monitoring["Temperature"], monitoring["Temperature_2"]
    uris = [client.ua_get_namespace_uri(var.ua_node.nodeid.NamespaceIndex) for var in (plain, suffixed)]
    assert {var.ua_node.nodeid.Identifier for var in (plain, suffixed)} == {
        "M1.Monitoring.Temperature",
        "raw.duplicate",
    }
    assert uris[0] < uris[1]


async def test_collections_are_keyed_by_segment(client):
    machine = client.machines["M1"]

    assert all(key == obj.path.name for key, obj in machine.components.items())
    assert all(key == obj.path.name for key, obj in machine.method_set.items())
    assert sorted(machine.method_set) == ["Home", "Pick"]


# --------------------------------------------------------------------------- shared variables


async def test_shared_variable_is_one_object_with_an_alias(client):
    machine = client.machines["M1"]
    in_parameters = machine.parameter_set["Force"]
    in_monitoring = machine.monitoring["Force"]

    assert in_parameters is in_monitoring
    assert isinstance(in_parameters, RemoteVariable)
    paths = {in_parameters.path, *in_parameters.aliases}
    assert paths == {ObjectPath.parse("/M1/ParameterSet/Force"), ObjectPath.parse("/M1/Monitoring/Force")}
    assert client.resolve("/M1/ParameterSet/Force") is client.resolve("/M1/Monitoring/Force")


async def test_find_lists_a_shared_variable_once(client):
    assert len(client.find("/M1/**/Force")) == 1


# --------------------------------------------------------------------------- resolve and find


async def test_resolve_optional_and_unknown_paths(client):
    assert client.resolve_optional("/M1/SkillSet/Drop") is None
    with pytest.raises(KeyError):
        client.resolve("/M1/SkillSet/Drop")


async def test_find_skills_everywhere(client):
    skills = client.find("/M1/**/SkillSet/*")

    assert [str(skill.path) for skill in skills] == [
        "/M1/Components/Gripper/Components/Finger/SkillSet/Grip",
        "/M1/Components/Gripper/SkillSet/Grip",
        "/M1/SkillSet/Pick",
    ]
    assert all(type(skill) is RemoteSkill for skill in skills)


async def test_relative_lookups_on_objects(client):
    gripper = client.resolve("/M1/Components/Gripper")

    assert gripper.resolve("SkillSet/Grip") is client.resolve("/M1/Components/Gripper/SkillSet/Grip")
    assert [str(obj.path) for obj in gripper.find("**/SkillSet/*")] == [
        "/M1/Components/Gripper/Components/Finger/SkillSet/Grip",
        "/M1/Components/Gripper/SkillSet/Grip",
    ]


async def test_every_object_resolves_by_its_path(client):
    objects = client.find("/**")

    assert len(objects) > 50
    assert all(client.resolve(obj.path) is obj for obj in objects)


# --------------------------------------------------------------------------- browse rules written as strings


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def ruled_client(opensmi_server) -> AsyncGenerator[RemoteServer]:
    """A second client (another user) that browses skills only below the gripper and the machine's own Pick."""
    _, _, url = opensmi_server
    rules = [
        browse_when(match_all, EVERYTHING_BUT_SKILLS),
        browse_when(match_path("/M1/Components/Gripper"), BrowseFeature.SKILL_SET),
        browse_when(match_path_prefix("/M1/Components/Gripper/Components"), BrowseFeature.SKILL_SET),
        browse_when(match_glob("/M?"), BrowseFeature.SKILL_SET),
    ]
    async with RemoteServer(
        url, username="operator", password="operator", browse_rules=rules, auto_reconnect=False
    ) as remote:
        yield remote


async def test_string_browse_rules_match(ruled_client):
    machine = ruled_client.machines["M1"]
    gripper = machine.components["Gripper"]

    assert list(gripper.skill_set) == ["Grip"]  # match_path
    assert list(gripper.components["Finger"].skill_set) == ["Grip"]  # match_path_prefix
    assert list(machine.skill_set) == ["Pick"]  # match_glob


async def test_objects_not_matched_by_a_rule_are_not_browsed(opensmi_server):
    _, _, url = opensmi_server
    rules = [browse_when(match_all, EVERYTHING_BUT_SKILLS)]
    async with RemoteServer(
        url, username="planner", password="planner", browse_rules=rules, auto_reconnect=False
    ) as remote:
        assert remote.find("/**/SkillSet/*") == []


async def test_ambiguous_owner_is_logged_once(opensmi_server):
    """Only the raw variable referenced by two groups with HasComponent has no decided owner."""
    _, _, url = opensmi_server
    with capture_logs() as logs:
        async with RemoteServer(url, username="remote", password="remote", auto_reconnect=False) as remote:
            shared = remote.resolve("/M1/ParameterSet/Shared")
            assert remote.resolve("/M1/Monitoring/Shared") is shared

    ambiguous = [log for log in logs if log["event"].startswith("Node has several owners")]
    assert [(log["log_level"], log["path"]) for log in ambiguous] == [("warning", str(shared.path))]


async def test_server_owner_is_canonical(client):
    """opensmi-server lists the variable in Monitoring with Organizes; ParameterSet owns it."""
    force = client.resolve("/M1/ParameterSet/Force")

    assert force.path == ObjectPath.parse("/M1/ParameterSet/Force")
    assert force.aliases == frozenset({ObjectPath.parse("/M1/Monitoring/Force")})


async def test_users_belong_to_the_server(opensmi_server, client):
    server, _, _ = opensmi_server
    operator = client.resolve("/Users/operator")

    assert set(client.users) == set(server.access_control.users)
    assert client.users["operator"] is operator
    assert operator.parent is None
    assert operator.aliases == frozenset()
    assert client.resolve_optional("/M1/Users/operator") is None
    assert not hasattr(client.machines["M1"], "users")


async def test_users_from_the_machines_without_server_wide_folder(legacy_server):
    """Servers before opensmi-server 0.3 list the same user nodes below every machine."""
    server, url = legacy_server
    with capture_logs() as logs:
        async with RemoteServer(url, username="remote", password="remote", auto_reconnect=False) as remote:
            operator = remote.resolve("/Users/operator")

            assert remote.users["operator"] is operator
            assert set(remote.users) == set(server.access_control.users)  # once each, though listed by two machines
            assert remote.resolve_optional("/M1/Users/operator") is None

    assert [log["log_level"] for log in logs if log["event"].startswith("Server has no Objects/Users")] == ["info"]


async def test_users_follow_the_browse_rules_of_the_root(opensmi_server):
    _, _, url = opensmi_server
    no_users = browse_when(match_all, ~BrowseFeature(0) & ~BrowseFeature.USERS)
    only_m1 = browse_when(match_path("/M1"), BrowseFeature.USERS)
    async with RemoteServer(
        url, username="remote", password="remote", auto_reconnect=False, browse_rules=[no_users, only_m1]
    ) as remote:
        assert remote.users == {}
