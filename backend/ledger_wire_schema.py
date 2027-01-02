"""R184 protocol v3 / B4: the typed wire shapes in ledger_writer_protocol.json, executable.

One small type language, used for v3 results and reads:
  str (1..maxStr chars, or any length for URLs/keys up to 2048), str? (null allowed), int (0..maxNano),
  bool, true, sha256 (64 lowercase hex), iso (ISO-8601 with offset), object, list[str], list[object], any,
  enum:a|b|c.
A value must carry exactly the declared fields (no extras); a field may be absent only where the
contract marks it optional (``challenge`` attestation fields appear once attested).
"""
import json
import os
import re
from datetime import datetime

from ledger_key_names import with_keys

_PATH = os.path.join(os.path.dirname(__file__), "ledger_writer_protocol.json")
CONTRACT = with_keys(json.load(open(_PATH)))
_SHA = re.compile(r"[0-9a-f]{64}")
MAX_NANO = CONTRACT["limits"]["maxNano"]
OPTIONAL_READ_FIELDS = {"challenge": {"keyIdFp", "nonce", "policyDigest", "renderDigest", "snapshot"},
                        "owner_preview": {"attested"}}   # record_activation only (ChatGPT P11 H1)


def type_ok(tok, v):
    if tok == "any":
        return True
    if tok.endswith("?"):
        return v is None or type_ok(tok[:-1], v)
    if tok == "str":
        return type(v) is str and 0 < len(v) <= 2048
    if tok == "int":
        return type(v) is int and 0 <= v <= MAX_NANO
    if tok == "bool":
        return type(v) is bool
    if tok == "true":
        return v is True
    if tok == "sha256":
        return type(v) is str and _SHA.fullmatch(v) is not None
    if tok == "iso":
        if type(v) is not str:
            return False
        try:
            return datetime.fromisoformat(v).utcoffset() is not None
        except ValueError:
            return False
    if tok == "object":
        return type(v) is dict
    if tok == "list[str]":
        return type(v) is list and all(type(x) is str and x for x in v)
    if tok == "list[object]":
        return type(v) is list and all(type(x) is dict for x in v)
    if tok.startswith("enum:"):
        return type(v) is str and v in tok[5:].split("|")
    raise ValueError("unknown wire type " + tok)


def shape_ok(types, value, optional=frozenset()):
    if type(value) is not dict:
        return False
    if not set(types) - set(optional) <= set(value) <= set(types):
        return False
    return all(type_ok(types[k], v) for k, v in value.items())


def result_ok(command, value):
    """A v3 command's 200 result. Null-result commands must return exactly null."""
    if command in CONTRACT["nullResults"]:
        return value is None
    types = CONTRACT["resultTypes"].get(command)
    return types is not None and shape_ok(types, value)


def read_ok(kind, value):
    if value is None:
        return kind in CONTRACT["nullableReads"]
    return shape_ok(CONTRACT["readTypes"][kind], value, OPTIONAL_READ_FIELDS.get(kind, frozenset()))


def attempt_v3_ok(value):
    t = CONTRACT["attemptV3Types"]
    return type(value) is dict and all(k in value and type_ok(tok, value[k]) for k, tok in t.items())
