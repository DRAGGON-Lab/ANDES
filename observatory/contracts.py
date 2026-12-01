"""Closed Observatory contracts and exact byte handling."""
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import stat

from referencing import Resource
from resolve_release import parse_json
from validate_experience import (
    CONTEXT, CONTEXT_VALIDATOR, EVENT_VALIDATOR, FORMAT, LOCAL_SCHEMAS, MAX_CONTEXT_BYTES,
    MAX_EVENT_BYTES, MAX_EVENTS, SCHEMA, StrictValidator, SyntheticContext, check_resource,
    structure_errors,
)

LIVE = "2.0.0"
SYNTHETIC = "1.0.0"
COLLECTOR_VERSION = "1.0.0"
TRANSACTION_BYTES = 16 * 1024 * 1024
EVENT_TYPES = tuple(SCHEMA["$defs"]["event_type"]["enum"])
FACT_CATEGORIES = ("a31_metadata", "github_metadata", "lineage_metadata")
CATEGORIES = (*EVENT_TYPES, *FACT_CATEGORIES)
ADAPTERS = ("manual", "exec-json", "hooks")
POLICY = {
    "version": "1.0.0",
    "status": "proposed",
    "collection_default": "disabled",
    "live_access": "controlled",
    "pilot_role": "maintainer",
    "max_retention_days": 90,
    "collector_version": COLLECTOR_VERSION,
    "event_contract": LIVE,
}

# The v2 document reuses the v1 field and family constraints by reference.
LIVE_SCHEMA = json.loads((Path(__file__).resolve().parents[1] / "schemas" /
                          "experience-event-v2.schema.json").read_bytes())
live_registry = LOCAL_SCHEMAS.with_resource(LIVE_SCHEMA["$id"], Resource.from_contents(LIVE_SCHEMA))
LIVE_VALIDATOR = StrictValidator(LIVE_SCHEMA, registry=live_registry, format_checker=FORMAT)
FIELD_VALIDATORS = {
    name: StrictValidator({"$ref": SCHEMA["$id"] + "#/$defs/" + name},
                          registry=LOCAL_SCHEMAS, format_checker=FORMAT)
    for name in ("uuid", "id", "sha256", "timestamp", "version")
}


class Refusal(ValueError):
    """An operator-visible error with content-independent diagnostics."""


def encode(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
            + "\n").encode("ascii")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


POLICY_SHA256 = digest(encode(POLICY))


def utc_now():
    return datetime.now(timezone.utc)


def stamp(value):
    return value.isoformat(timespec="microseconds").replace("+00:00", "Z")


def instant(value):
    check_field("timestamp", value)
    return datetime.fromisoformat(value)


def check_field(name, value):
    if not FIELD_VALIDATORS[name].is_valid(value):
        raise Refusal(f"invalid_{name}")


def bounded_read(path, limit=MAX_EVENT_BYTES):
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                raise Refusal("input_type_or_size")
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise Refusal("input_size_limit")
        return raw
    except OSError:
        raise Refusal("input_unreadable") from None


def decode(raw):
    try:
        value = parse_json(raw, "input")
        # Reject non-finite values even under native fields the projection drops.
        encode(value)
        return value
    except (ValueError, RecursionError, OverflowError):
        raise Refusal("invalid_json") from None


def require_clean(errors):
    if errors:
        raise Refusal(", ".join(f"{code} {field}" for code, field in sorted(errors)))


@dataclass(frozen=True)
class Record:
    raw: bytes
    sha256: str
    event: dict

    @property
    def key(self):
        return self.event["project_id"], self.event["event_id"]


def parse_event(raw):
    if not 0 < len(raw) <= MAX_EVENT_BYTES:
        raise Refusal("event_input_limit")
    event = decode(raw)
    version = event.get("schema_version") if isinstance(event, dict) else None
    if version == SYNTHETIC:
        errors = structure_errors(event, "event", EVENT_VALIDATOR, SCHEMA["properties"])
    elif version == LIVE:
        errors = set()
        try:
            for error in LIVE_VALIDATOR.iter_errors(event):
                field = next(iter(error.absolute_path), None)
                location = f"event/{field}" if field in LIVE_SCHEMA["properties"] else "event"
                errors.add(("invalid_event", location))
        except RecursionError:
            raise Refusal("invalid_event event") from None
    else:
        raise Refusal("unsupported_event_version")
    require_clean(errors)
    check_resource(event, errors)
    dimensions = event.get("dimensions", {})
    if dimensions and dimensions["provenance"] != event["provenance"]:
        errors.add(("dimension_provenance_mismatch", "event/dimensions"))
    if "counter_epoch" in dimensions and event["event_type"] != "resource_sample":
        errors.add(("dimension_counter_scope_mismatch", "event/dimensions"))
    if "experiment_id" in dimensions and dimensions["provenance"] not in {"human_feedback", "simulated"}:
        errors.add(("experiment_authority_required", "event/dimensions"))
    require_clean(errors)
    return Record(raw, digest(raw), event)


def synthetic_context(path):
    return read_synthetic_context(bounded_read(path, MAX_CONTEXT_BYTES))


def read_synthetic_context(raw):
    document = decode(raw)
    errors = structure_errors(document, "context", CONTEXT_VALIDATOR, CONTEXT["properties"])
    require_clean(errors)
    context = SyntheticContext(document, errors)
    require_clean(errors)
    return context
