"""Bounded native projections. Raw input is used only for local correlation."""
from uuid import UUID

from .contracts import LIVE, MAX_EVENT_BYTES, Refusal, check_field, decode, encode, stamp

RUNTIME = "0.172.0"
NATIVE_LINE_LIMIT = MAX_EVENT_BYTES
HOOK_TIMEOUT = 2
HOOK_LOCK_SECONDS = 0.12
# Candidate mappings are restricted to the interfaces exercised by the probe.
HOOK_EVENTS = {
    "SessionStart": "session_started", "SessionEnd": "session_ended",
    "UserPromptSubmit": "turn_started", "PostToolUse": "tool_outcome",
}
TOOL_ITEMS = {
    "command_execution": "codex.command", "file_change": "codex.patch",
    "mcp_tool_call": "codex.mcp", "collab_tool_call": "codex.collaboration", "web_search": "codex.search",
}
TOOL_STATES = {"completed": "succeeded", "failed": "failed"}
USAGE = {
    "input_tokens": "input_tokens", "output_tokens": "output_tokens",
    "cached_input_tokens": "cached_input_tokens", "reasoning_output_tokens": "reasoning_tokens",
}


def bounded_identity(value):
    return isinstance(value, str) and 0 < len(value) <= 256


class NativeProjection:
    def __init__(self, token, grant, clock, *, run=None, synthetic=False):
        self.token = token
        self.grant = grant
        self.clock = clock
        self.run = run
        self.synthetic = synthetic
        self.session = None
        self.turn = None
        self.turn_number = 0

    def identifier(self, *source):
        return str(UUID(hex=self.token("native-v1", self.grant["project_id"], self.grant["consent_ref"],
                                       *source)[:32], version=4))

    def record(self, family, body, identity, *, turn=None):
        if family not in self.grant["event_types"]:
            return []
        event = {
            "schema_version": "1.0.0" if self.synthetic else LIVE,
            "dataset": "synthetic" if self.synthetic else "live",
            **{field: self.grant[field] for field in ("project_id", "collector", "policy_sha256",
                                                      "consent_ref", "retention_until")},
            "access": self.grant.get("access", "controlled"),
            "event_id": self.identifier("event", family, self.session, turn, identity),
            "recorded_at": stamp(self.clock()),
            "observation_time": {"unknown": "not_observed"},
            "source": {"kind": "unknown", "reason": "not_observed"},
            "session_id": self.session, "turn_id": turn, "task": {"kind": "unlinked"},
            "event_type": family, "provenance": "observed", "data": {"observed": body},
        }
        if not self.synthetic:
            event["dimensions"] = {"provenance": "observed", "environment": "native"}
        return [encode(event)]

    def session_start(self, runtime):
        observed = {"runtime": runtime}
        if self.synthetic:
            observed["runtime_version"] = RUNTIME
        return self.record("session_started", observed, "start")

    def exec_event(self, item):
        kind = item.get("type") if isinstance(item, dict) else None
        if kind == "thread.started" and bounded_identity(item.get("thread_id")):
            self.session = self.identifier("session", "exec-json", item["thread_id"])
            self.turn = None
            return self.session_start("codex_cli")
        if self.session is None:
            return []
        if kind == "turn.started":
            self.turn_number += 1
            self.turn = self.identifier("turn", "exec-json", self.session, self.run, self.turn_number)
            return self.record("turn_started", {"initiator": "unknown"}, "start", turn=self.turn)
        if self.turn is None:
            return []
        if kind == "turn.completed" or kind == "turn.failed":
            turn, self.turn = self.turn, None
            outcome = "succeeded" if kind == "turn.completed" else "failed"
            rows = self.record("turn_completed", {"outcome": outcome}, "terminal", turn=turn)
            if kind == "turn.completed":
                rows.extend(self.usage(item.get("usage"), turn))
            return rows
        if kind == "item.completed":
            return self.tool(item.get("item"))
        return []

    def usage(self, usage, turn):
        usage = usage if isinstance(usage, dict) else {}
        values = {name: value for name in USAGE if type(value := usage.get(name)) is int and 0 <= value < 2 ** 63}
        rows = []
        for native, metric in USAGE.items():
            value = values.get(native)
            inclusive = {
                "cached_input_tokens": "input_tokens",
                "reasoning_output_tokens": "output_tokens",
            }.get(native)
            if inclusive in values and value is not None and value > values[inclusive]:
                value = None
            sample = {
                "metric": metric, "unit": "tokens", "semantics": "incremental",
                "scope": {"kind": "turn", "id": turn},
                "measurement": {"omission": "not_observed"} if value is None else {"value": value},
            }
            rows.extend(self.record("resource_sample", sample, metric, turn=turn))
        return rows

    def tool(self, item):
        if not isinstance(item, dict) or not bounded_identity(item.get("id")):
            return []
        kind = item.get("type")
        if not isinstance(kind, str) or kind not in TOOL_ITEMS:
            return []
        status = item.get("status")
        outcome = TOOL_STATES.get(status, "unknown") if isinstance(status, str) else "unknown"
        return self.record("tool_outcome", {"tool_id": TOOL_ITEMS[kind], "outcome": outcome},
                           item["id"], turn=self.turn)

    def hook_event(self, item):
        if not isinstance(item, dict) or not bounded_identity(item.get("session_id")):
            return []
        name = item.get("hook_event_name")
        if not isinstance(name, str) or name not in HOOK_EVENTS:
            return []
        self.session = self.identifier("session", "hooks", item["session_id"])
        if name == "SessionStart":
            return self.session_start("other") if item.get("source") == "startup" else []
        if name == "SessionEnd":
            return self.record("session_ended", {"outcome": "unknown"}, "end")
        if not bounded_identity(item.get("turn_id")):
            return []
        turn = self.identifier("turn", "hooks", self.session, item["turn_id"])
        if name == "UserPromptSubmit":
            return self.record("turn_started", {"initiator": "unknown"}, "start", turn=turn)
        if item.get("tool_name") == "Bash" and bounded_identity(item.get("tool_use_id")):
            return self.record("tool_outcome", {"tool_id": "codex.command", "outcome": "unknown"},
                               item["tool_use_id"], turn=turn)
        return []


def bounded_lines(stream):
    while line := stream.readline(NATIVE_LINE_LIMIT + 1):
        if len(line) <= NATIVE_LINE_LIMIT:
            yield line
        else:
            while line and not line.endswith(b"\n"):
                line = stream.readline(NATIVE_LINE_LIMIT + 1)
            yield None


def consume_exec(archive, project, cwd, run, stream):
    check_field("uuid", run)
    grant = archive.collect_context(project, "exec-json", cwd)
    projection = NativeProjection(archive.token, grant, archive.now, run=run)
    counts = {"admitted": 0, "ignored": 0, "refused": 0}
    for raw in bounded_lines(stream):
        try:
            if raw is None:
                raise Refusal("native_line_limit")
            event = decode(raw)
            if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                raise Refusal("invalid_native_event_type")
        except Refusal:
            projection.turn = None
            counts["refused"] += 1
            continue
        records = projection.exec_event(event)
        if not records:
            counts["ignored"] += 1
            continue
        try:
            counts["admitted"] += archive.admit(records, adapter="exec-json")
        except Refusal:
            counts["refused"] += 1
    return counts


def collect_hook(archive, project, cwd, raw):
    if not raw or len(raw) > NATIVE_LINE_LIMIT:
        return 0
    event = decode(raw)
    if not isinstance(event, dict) or event.get("cwd") != str(cwd):
        return 0
    grant = archive.collect_context(project, "hooks", cwd)
    projection = NativeProjection(archive.token, grant, archive.now)
    records = projection.hook_event(event)
    return archive.admit(records, adapter="hooks", timeout=HOOK_LOCK_SECONDS) if records else 0
