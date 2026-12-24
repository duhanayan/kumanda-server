"""Empty resources built from the client's own API description (`recorded.schema()`).

The description lists every type the client's API uses with its fields. Resources that were never recorded (ready
check, a full draft, end of game) are built from it, so they carry the field names and value types the real client
sends. Values follow the client's conventions seen in the recordings: numbers 0, texts "", lists and maps empty,
an enum its member with value 0 (or the lowest), an optional field null.
"""

import copy
import functools

from fakeclient import recorded

_NUMBERS = {"int8", "int16", "int32", "int64", "uint8", "uint16", "uint32", "uint64"}
_FLOATS = {"float", "double"}


@functools.lru_cache(maxsize=1)
def types():
    return {t["name"]: t for t in recorded.schema()["types"]}


@functools.lru_cache(maxsize=1)
def functions():
    return {f["name"]: f for f in recorded.schema()["functions"]}


def has_type(name):
    return name in types()


def enum_values(name):
    """Member names of an enum type, by value."""
    return [v["name"] for v in sorted(types()[name]["values"], key=lambda v: v["value"])]


def fields(name):
    return [f["name"] for f in types()[name]["fields"]]


def _value(ref, optional, depth):
    kind, element = ref["type"], ref["elementType"]
    if kind == "bool":
        return False
    if kind in _NUMBERS:
        return 0
    if kind in _FLOATS:
        return 0.0
    if kind == "string":
        return ""
    if kind == "vector":
        return []
    if kind == "map":
        return {}
    if kind == "object" or kind == "":
        return None if optional else {}
    t = types().get(kind)
    if t is None:
        return None
    if t["values"]:
        return enum_values(kind)[0]
    if optional or depth > 6:
        return None
    return _blank(kind, depth + 1)


def _blank(name, depth=0):
    return {f["name"]: _value(f["type"], f.get("optional"), depth) for f in types()[name]["fields"]}


@functools.lru_cache(maxsize=256)
def _cached_blank(name):
    return _blank(name)


def blank(type_name, /, **values):
    """A new resource of type `type_name` with empty values, then `values` set. Unknown keys are an error: a typo
    here would silently invent a field the real client does not have."""
    out = copy.deepcopy(_cached_blank(type_name))
    for key, value in values.items():
        if key not in out:
            raise KeyError(f"{type_name} has no field {key!r}")
        out[key] = value
    return out
