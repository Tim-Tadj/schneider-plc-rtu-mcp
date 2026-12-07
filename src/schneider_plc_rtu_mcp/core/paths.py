"""Typed path and XML argument markers.

Operations annotate arguments with these ``typing.Annotated`` aliases; the
dispatcher reads the markers and checks the values against the read and write
roots (paths) or the safe XML parser (inline XML). The markers carry no JSON
schema information, so generated tool schemas stay plain strings.
"""

from __future__ import annotations

import inspect
import types
import typing
from dataclasses import dataclass
from typing import Annotated, Any


@dataclass(frozen=True)
class PathArg:
    """A filesystem path argument.

    ``write`` checks against the write roots instead of the read roots.
    ``xml_file`` also parses the file with the safe XML parser before use.
    """

    write: bool = False
    xml_file: bool = False


@dataclass(frozen=True)
class XmlArg:
    """Inline XML text, parsed with the safe XML parser before use."""


ReadPath = Annotated[str, PathArg()]
WritePath = Annotated[str, PathArg(write=True)]
XmlFilePath = Annotated[str, PathArg(xml_file=True)]
XmlText = Annotated[str, XmlArg()]

Marker = PathArg | XmlArg


def marker_of(annotation: Any) -> Marker | None:
    """The path or XML marker of one annotation, looking inside ``X | None``."""
    if annotation is inspect.Parameter.empty or annotation is None:
        return None
    if typing.get_origin(annotation) is Annotated:
        for item in annotation.__metadata__:
            if isinstance(item, (PathArg, XmlArg)):
                return item
        return None
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        for member in typing.get_args(annotation):
            found = marker_of(member)
            if found is not None:
                return found
    return None


def typed_arguments(signature: inspect.Signature) -> dict[str, Marker]:
    """Parameter name -> marker for every marked parameter of a signature."""
    found = {}
    for name, parameter in signature.parameters.items():
        marker = marker_of(parameter.annotation)
        if marker is not None:
            found[name] = marker
    return found
