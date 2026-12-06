"""Versions of Mir Commander and of extensions: MAJOR.MINOR.PATCH ("0.10.0"), compared as numbers.

The pre-release and build parts of semver ("1.0.0-beta.1") are not allowed: allowing them later breaks nothing.
"""

import re

_VERSION = r"\d+\.\d+\.\d+"
PATTERN = f"^{_VERSION}$"  # for pydantic fields


def version_key(version: str) -> tuple[int, ...]:
    """A version as numbers, for comparing: "0.10.0" is newer than "0.9.0". ValueError if it is not MAJOR.MINOR.PATCH."""
    if re.fullmatch(_VERSION, version) is None:
        raise ValueError(f"{version!r} is not a version MAJOR.MINOR.PATCH")
    return tuple(int(part) for part in version.split("."))
