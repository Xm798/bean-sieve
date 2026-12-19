"""Render single YAML scalars for the hand-laid-out snippets the CLI prints."""

from __future__ import annotations

from io import StringIO

from ruamel.yaml import YAML
from ruamel.yaml.scalarstring import DoubleQuotedScalarString

_YAML = YAML()
_YAML.width = 2**31 - 1
_YAML.allow_unicode = True


def yaml_scalar(value: str, *, quoted: bool = True) -> str:
    """Return ``value`` as a one-line YAML scalar that loads back unchanged.

    ``quoted=True`` always yields a double-quoted scalar; ``quoted=False`` lets
    the emitter write a plain scalar and quote only when plain text would load
    as something else.
    """
    buf = StringIO()
    # A bare scalar document ends in a "..." marker, so dump a one-key mapping
    # and cut the key off.
    _YAML.dump({"v": DoubleQuotedScalarString(value) if quoted else value}, buf)
    return buf.getvalue().rstrip("\n").removeprefix("v: ")
