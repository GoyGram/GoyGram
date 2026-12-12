from __future__ import annotations

from collections.abc import Sequence
import json
from typing import cast

from goygram.transports._botapi_files import PathUpload
from goygram.transports._botapi_parameters import PARAMETERS

_ALIASES = {
    "getchatmemberscount": "getchatmembercount",
    "kickchatmember": "banchatmember",
}
_FILE_TYPES = (bytes, bytearray, memoryview)


def _structured(value: object) -> object:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def _file(value: object) -> bool:
    if isinstance(value, _FILE_TYPES + (PathUpload,)):
        return True
    if not isinstance(value, tuple):
        return False
    parts = cast(tuple[object, ...], value)
    return (
        len(parts) in (2, 3)
        and isinstance(parts[0], str)
        and isinstance(parts[1], _FILE_TYPES)
        and (len(parts) == 2 or isinstance(parts[2], str))
    )


def _mentions_attachment(value: object, reference: str) -> bool:
    if isinstance(value, str):
        if value == reference:
            return True
        if value.lstrip().startswith(("[", "{")):
            value = _structured(value)
    if isinstance(value, dict):
        return any(_mentions_attachment(v, reference) for v in cast(dict[object, object], value).values())
    if isinstance(value, (list, tuple)):
        return any(_mentions_attachment(v, reference) for v in cast(Sequence[object], value))
    return False


def _matches(value: object, kind: str) -> bool:
    if kind.startswith("Array of "):
        array = _structured(value)
        if not isinstance(array, (list, tuple)):
            return False
        inner = kind[9:]
        if inner == "Integer":
            return all(type(item) is int for item in cast(Sequence[object], array))
        if inner == "String":
            return all(isinstance(item, str) for item in cast(Sequence[object], array))
        return True
    if " or " in kind:
        return any(_matches(value, member) for member in kind.split(" or "))
    if kind == "Integer":
        return type(value) is int
    if kind == "Float":
        return type(value) in (int, float)
    if kind == "Boolean":
        return type(value) is bool
    if kind == "String":
        return isinstance(value, str)
    if kind == "InputFile":
        return _file(value) or isinstance(value, str) and value.startswith("attach://")
    return isinstance(_structured(value), dict) or callable(getattr(type(value), "to_dict", None))


def validate(method: str, data: dict[str, object] | None) -> None:
    method_key = method.lower()
    fields = PARAMETERS.get(_ALIASES.get(method_key, method_key))
    if fields is None:
        return
    payload = data or {}
    for name, value in payload.items():
        spec = fields.get(name)
        if spec is None:
            if _file(value) and any(
                _mentions_attachment(payload[key], f"attach://{name}") for key in fields if key in payload
            ):
                continue
            raise ValueError(f"Bot API {method}: unknown parameter {name!r}")
        kind, required = spec
        if value is None and not required:
            continue
        if not _matches(value, kind):
            raise TypeError(f"Bot API {method}: parameter {name!r} expects {kind}, got {type(value).__name__}")
    for name, (_, required) in fields.items():
        if required and name not in payload:
            raise ValueError(f"Bot API {method}: missing required parameter {name!r}")
