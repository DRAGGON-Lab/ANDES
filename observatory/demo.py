"""Synthetic fixture through the production projection, validator and archive."""
from datetime import timedelta
from pathlib import Path

from validate_experience import SyntheticContext

from .contracts import EVENT_TYPES, POLICY_SHA256, Refusal, decode, encode, instant, require_clean, stamp
from .imports import project_a31, project_github
from .native import NativeProjection

FIXTURES = Path(__file__).resolve().parent / "fixtures"
PROJECT = "f8045dcc-cdc2-4a3b-b54a-ab91f815bf09"
CONSENT = "0efd40d4-84c0-44ab-a5c8-65a46ecf45f1"
COLLECTOR = "059863b5-44b8-4091-8cc1-0154bbbaa612"


def populate_demo(archive):
    if archive.dataset != "synthetic":
        raise Refusal("demo_requires_synthetic_archive")
    with archive.connection(write=True) as db:
        db.execute("INSERT OR IGNORE INTO archive VALUES('demo_epoch', ?)", (stamp(archive.now()),))
        demo_time = instant(db.execute("SELECT value FROM archive WHERE key='demo_epoch'").fetchone()[0])

    grant = {
        "project_id": PROJECT, "consent_ref": CONSENT, "status": "granted", "access": "public",
        "collector": {"id": COLLECTOR, "version": "1.0.0"}, "policy_sha256": POLICY_SHA256,
        "starts_at": stamp(demo_time - timedelta(days=1)), "ends_at": stamp(demo_time + timedelta(days=1)),
        "retention_until": stamp(demo_time + timedelta(days=7)), "event_types": list(EVENT_TYPES),
    }
    probe = NativeProjection(archive.token, grant, lambda: demo_time, run="demo", synthetic=True)
    rows = probe.exec_event({"type": "thread.started", "thread_id": "synthetic-demo"})
    for number in range(12):
        rows.extend(probe.exec_event({"type": "turn.started"}))
        rows.extend(probe.exec_event({"type": "item.completed", "item": {
            "id": f"synthetic-tool-{number}", "type": "command_execution",
            "status": "completed" if number != 5 else "failed",
            "command": "discarded command text in the synthetic fixture",
        }}))
        rows.extend(probe.exec_event({"type": "turn.completed", "usage": {
            "input_tokens": 100, "output_tokens": 30, "cached_input_tokens": 20,
            "reasoning_output_tokens": 6 if number < 9 else None,
        }}))
    rows.extend(probe.record("session_ended", {"outcome": "succeeded"}, "end"))
    for index in range(6):
        family = "human_correction" if index < 4 else "human_approval"
        row = decode(probe.record(family, {"target": "scope"}, str(index))[0])
        row.update(provenance="simulated", data={"simulated": {"target": "scope"}})
        rows.append(encode(row))

    task = FIXTURES.parents[1] / "tests" / "fixtures" / "task-evidence"
    project, evidence = project_a31(task / "l1-caller-context.json", [
        task / f"l1-{name}.json" for name in ("contract", "attempt", "check", "assessment", "handoff")
    ])
    if project != PROJECT:
        raise Refusal("demo_fixture_project_mismatch")
    binding = next(value for kind, _, _, value in evidence if kind == "binding")
    linked = {"kind": "linked", **{field: binding[field]
                                  for field in ("task_id", "contract_sha256", "attempt_id", "attempt_sha256")}}
    for family, name in (("skill_invoked", "andes.verify"), ("skill_loaded", "andes.verify")):
        row = decode(probe.record(family, {"skill_id": name}, name)[0])
        row.update(task=linked, source=binding["source"], observation_time={"at": stamp(demo_time)})
        rows.append(encode(row))
    errors = set()
    context = SyntheticContext({"as_of": stamp(demo_time), "grants": [grant], "task_bindings": [binding],
                                "parent_tasks": [], "public_approvals": []}, errors)
    require_clean(errors)
    # The project contains only committed synthetic fixture inputs.
    archive.store_facts(project, evidence, category="a31_metadata", synthetic=True)
    project, github = project_github((FIXTURES / "pr-80.json").read_bytes())
    archive.store_facts(project, github, category="github_metadata", synthetic=True)
    archive.admit(rows, synthetic=context)
    return project
