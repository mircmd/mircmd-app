"""Versions of Mir Commander and of extensions."""

import pytest

from mir_commander.versions import version_key


def test_versions_compare_as_numbers():
    assert version_key("0.10.0") > version_key("0.9.0")
    assert version_key("1.0.0") > version_key("0.99.99")


@pytest.mark.parametrize("version", ["1.0", "1.0.0-beta.1", "v1.0.0", "1.0.0\n", ""])
def test_only_major_minor_patch_is_a_version(version):
    with pytest.raises(ValueError):
        version_key(version)
