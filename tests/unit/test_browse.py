# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

"""Tests for browse rule matchers on ObjectPath."""

from __future__ import annotations

import pytest

from opensmi.client import ObjectPath
from opensmi.client.browse import DEFAULT_BROWSE_RULE, match_glob, match_name, match_path, match_path_prefix

GRIPPER = ObjectPath.parse("/M1/Components/Gripper")


def test_default_rule_browses_everything():
    assert DEFAULT_BROWSE_RULE.match(ObjectPath.parse("/M1/Anything"))


@pytest.mark.parametrize("path", ["/M1/Components/Gripper", GRIPPER])
def test_match_path_accepts_str_and_object_path(path):
    assert match_path(path)(GRIPPER)
    assert not match_path(path)(GRIPPER / "SkillSet")


def test_match_path_prefix():
    match = match_path_prefix("/M1/Components")

    assert match(GRIPPER)
    assert match(ObjectPath.parse("/M1/Components"))
    assert not match(ObjectPath.parse("/M1/ComponentsX"))


def test_match_name():
    assert match_name("Gripper")(GRIPPER)


def test_match_glob():
    assert match_glob("/M1/**/Grip*")(GRIPPER)
    assert not match_glob("/M1/*")(GRIPPER)


@pytest.mark.parametrize("make", [match_path, match_path_prefix, match_glob])
def test_invalid_paths_fail_when_the_rule_is_made(make):
    with pytest.raises(ValueError, match="Path"):
        make("M1/*")
