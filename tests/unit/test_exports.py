# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

"""`opensmi.client.__all__` lists exactly the public names of the package."""

import opensmi.client as client


def test_all_names_exist():
    assert [name for name in client.__all__ if not hasattr(client, name)] == []


def test_every_public_class_is_in_all():
    public = {name for name, value in vars(client).items() if not name.startswith("_") and isinstance(value, type)}

    assert sorted(public - set(client.__all__)) == []


def test_all_is_sorted():
    assert client.__all__ == sorted(client.__all__)
