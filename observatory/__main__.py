"""Run the ANDES Observatory operator commands."""
import argparse
import hmac
import json
from pathlib import Path
import shlex
import sqlite3
import sys

from .analytics import FILTERS, Query
from .archive import ARCHIVE_VERSION, DEFAULT_CEILING, Archive
from .contracts import (
    ADAPTERS, CATEGORIES, COLLECTOR_VERSION, LIVE, MAX_CONTEXT_BYTES, MAX_EVENTS, POLICY, POLICY_SHA256,
    SYNTHETIC, TRANSACTION_BYTES, Refusal, bounded_read, check_field, decode, digest, instant,
    stamp, synthetic_context,
)
from .demo import populate_demo
from .exports import export
from .imports import project_a31, project_github, project_lineage
from .native import HOOK_EVENTS, RUNTIME, consume_exec
from .proposals import disposition, validate_rules
from .server import serve
from .setup import instrument


def add_scope(parser):
    parser.add_argument("--project", action="append", required=True, help="Authorized project UUID. Repeat for another.")
    parser.add_argument("--filter", action="append", default=[], metavar="KEY=VALUE",
                        help="Filter keys: " + ", ".join(FILTERS))


def add_project(parser):
    parser.add_argument("--project", required=True, help="Authorized project UUID.")


def parser():
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--archive", type=Path, required=True, help="Explicit canonical owner-only directory.")
    commands = cli.add_subparsers(dest="command", required=True)

    def command(name, help):
        return commands.add_parser(name, help=help, allow_abbrev=False)

    init = command("init", "Initialize an empty, separate archive.")
    init.add_argument("--dataset", required=True, choices=("live", "synthetic"))
    init.add_argument("--ceiling-bytes", type=int, default=DEFAULT_CEILING)
    doctor = command("doctor", "Print schema, policy, lock mode and capability information.")
    doctor.add_argument("--migration", action="store_true", help="Preview archive format compatibility.")
    doctor.add_argument("--reconstruct", action="store_true", help="Preview reconstructing event indexes.")
    doctor.add_argument("--approve")
    command("status", "Print local bindings, consent state and archive information.")
    demo = command("demo", "Populate the synthetic walkthrough.")
    demo.add_argument("--serve", action="store_true")
    server = command("serve", "Open a scoped read-only loopback dashboard.")
    add_scope(server)

    importer = command("import", "Read explicitly selected files or a user-started managed stream.")
    importer.add_argument("kind", choices=("events", "a31", "github", "exec-json"))
    importer.add_argument("files", type=Path, nargs="*")
    importer.add_argument("--context", type=Path)
    importer.add_argument("--lineage", type=Path)
    importer.add_argument("--project")
    importer.add_argument("--run-id")
    importer.add_argument("--cwd", type=Path)

    inspect = command("inspect", "Find a task detail or normalized event pin in the current selection.")
    add_scope(inspect)
    inspect.add_argument("--event")
    inspect.add_argument("--task-detail")
    report = command("report", "Report measurements from the same queries as the dashboard.")
    add_scope(report)
    report.add_argument("--view", choices=("overview", "projects", "tasks", "skills", "experiments",
                                          "opportunities", "privacy"), default="overview")
    report.add_argument("--search", default="")
    report.add_argument("--offset", type=int, default=0)
    report.add_argument("--limit", type=int, default=20)
    propose = command("propose", "List proposals or record an audited human disposition.")
    add_scope(propose)
    propose.add_argument("--rules", type=Path)
    propose.add_argument("--proposal")
    propose.add_argument("--disposition", choices=("investigate", "accepted", "dismissed", "deferred"))

    consent = command("consent", "Create or revoke an operator consent grant.")
    add_project(consent)
    consent.add_argument("action", choices=("grant", "revoke"))
    consent.add_argument("--category", action="append", choices=CATEGORIES)
    consent.add_argument("--until")
    consent.add_argument("--retain-until")
    consent.add_argument("--grant")
    setup = command("setup", "Bind a project or preview/apply project-local hook instrumentation.")
    add_project(setup)
    setup.add_argument("action", choices=("bind", "hooks", "recover"))
    setup.add_argument("--path", type=Path)
    setup.add_argument("--adapter", choices=ADAPTERS)
    setup.add_argument("--approve")
    enable = command("enable", "Apply a local activation backed by exact policy and institutional approval.")
    add_project(enable)
    enable.add_argument("--grant", required=True)
    enable.add_argument("--approve-policy", required=True)
    enable.add_argument("--institutional-approval", type=Path, required=True)
    disable = command("disable", "Suspend intake while prior independently authorized data remains visible.")
    add_project(disable)
    uninstall = command("uninstall", "Preview or remove Observatory instrumentation only.")
    add_project(uninstall)
    uninstall.add_argument("--approve")

    for name in ("delete", "prune"):
        delete = command(name, "Preview or apply exact removal and dependent cleanup.")
        add_project(delete)
        if name == "delete":
            delete.add_argument("--event", action="append", default=[])
            delete.add_argument("--fact", action="append", default=[], metavar="KIND=ID")
        delete.add_argument("--approve")
    exporter = command("export", "Preview and approve a controlled or screened public export.")
    add_scope(exporter)
    exporter.add_argument("--event", action="append", default=[])
    exporter.add_argument("--proposal")
    exporter.add_argument("--rules", type=Path)
    exporter.add_argument("--public", action="store_true")
    exporter.add_argument("--approve")
    exporter.add_argument("--output", type=Path)
    exporter.add_argument("--show-preview", action="store_true")
    return cli


def assignments(values):
    pairs = [item.split("=", 1) for item in values]
    if any(len(item) != 2 or not all(item) for item in pairs):
        raise Refusal("expected_key_value")
    return pairs


def filters(values):
    pairs = assignments(values)
    result = dict(pairs)
    if len(pairs) != len(result):
        raise Refusal("repeated_filter")
    return result


def import_records(archive, args):
    if args.lineage:
        if args.kind != "a31" or args.context or args.files or args.project or args.cwd or args.run_id:
            raise Refusal("lineage_requires_one_independent_authorization_file")
        project, facts = project_lineage(bounded_read(args.lineage, MAX_CONTEXT_BYTES))
        return {"admitted": archive.store_facts(project, facts, category="lineage_metadata",
                                               synthetic=archive.dataset == "synthetic")}
    if args.kind == "exec-json":
        if args.files or args.context or not args.project or not args.cwd or not args.run_id:
            raise Refusal("exec_json_requires_project_cwd_and_run_id")
        return consume_exec(archive, args.project, args.cwd, args.run_id, sys.stdin.buffer)
    if args.project or args.cwd or args.run_id:
        raise Refusal("file_import_does_not_take_stream_parameters")
    if args.kind == "events":
        if not 0 < len(args.files) <= MAX_EVENTS:
            raise Refusal("event_input_count_limit")
        context = synthetic_context(args.context) if args.context else None
        payloads, size = [], 0
        for file in args.files:
            raw = bounded_read(file)
            size += len(raw)
            if size > TRANSACTION_BYTES:
                raise Refusal("transaction_input_limit")
            payloads.append(raw)
        return {"admitted": archive.admit(payloads, synthetic=context)}
    if args.kind == "a31":
        if not args.context:
            raise Refusal("independent_a31_context_required")
        project, facts = project_a31(args.context, args.files)
        category = "a31_metadata"
    else:
        if args.context or len(args.files) != 1:
            raise Refusal("one_sanitized_github_metadata_file_required")
        project, facts = project_github(bounded_read(args.files[0], MAX_CONTEXT_BYTES))
        category = "github_metadata"
    return {"admitted": archive.store_facts(project, facts, category=category, synthetic=archive.dataset == "synthetic")}


def activation(archive, args):
    if not hmac.compare_digest(args.approve_policy, POLICY_SHA256):
        raise Refusal("exact_policy_approval_required")
    raw = bounded_read(args.institutional_approval, 16 * 1024)
    proof = decode(raw)
    expected = {"schema_version": "1.0.0", "project_id": args.project, "consent_ref": args.grant,
                "policy_sha256": POLICY_SHA256, "policy_version": POLICY["version"],
                "role": "maintainer", "collector_version": COLLECTOR_VERSION}
    if not isinstance(proof, dict) or proof.keys() != expected.keys() | {"decision_sha256"} or any(
            proof[name] != value for name, value in expected.items()):
        raise Refusal("institutional_approval_scope_mismatch")
    check_field("sha256", proof["decision_sha256"])
    archive.activate(args.project, args.grant, institutional_pin=digest(raw))
    return {"enabled": True, "project": args.project, "consent_ref": args.grant}


def run(args):
    command = args.command
    if command == "init":
        Archive.init(args.archive, args.dataset, ceiling=args.ceiling_bytes)
        return {"dataset": args.dataset, "collection": "disabled", "schema_version": ARCHIVE_VERSION,
                "policy_sha256": POLICY_SHA256}
    if command == "demo":
        archive = Archive(args.archive) if args.archive.exists() else Archive.init(args.archive, "synthetic")
        project = populate_demo(archive)
        if args.serve:
            return serve(archive, [project])
        return {"dataset": archive.dataset, "project": project,
                "serve": shlex.join([sys.executable, "-m", "observatory", "--archive", str(archive.directory),
                                     "serve", "--project", project])}
    archive = Archive(args.archive)
    if command == "doctor":
        if args.approve is not None and not args.reconstruct:
            raise Refusal("no_reconstruction_requested")
        if args.reconstruct and args.migration:
            raise Refusal("choose_one_doctor_operation")
        if args.reconstruct:
            return archive.reconstruct(args.approve)
        if args.migration:
            return {"operation": "migration", "current_version": ARCHIVE_VERSION,
                    "target_version": ARCHIVE_VERSION, "status": "already_current"}
        return {"dataset": archive.dataset, "schema_version": ARCHIVE_VERSION, "policy": POLICY,
                "policy_sha256": POLICY_SHA256, "event_versions": [SYNTHETIC, LIVE],
                "sqlite": sqlite3.sqlite_version, "journal": "delete", "ceiling_bytes": archive.ceiling,
                "native": {"cli_version": RUNTIME, "hooks": list(HOOK_EVENTS),
                           "managed_stream": "exec-json", "desktop": "not_verified"}}
    if command == "status":
        with archive.connection() as db:
            now = stamp(archive.now())
            bindings = [{"project": row["id"], "adapter": row["adapter"], "path": row["path"], "enabled": bool(
                row["active"] and db.execute("""
                    SELECT 1 FROM grants WHERE project=? AND id=? AND revoked=0 AND starts<=? AND expires>?
                """, (row["id"], row["active"], now, now)).fetchone())
            } for row in db.execute("SELECT * FROM projects ORDER BY id")]
            table = [dict(row) for row in db.execute("SELECT project,id,starts,ends,expires,revoked FROM grants ORDER BY starts")]
        return {"dataset": archive.dataset, "policy_sha256": POLICY_SHA256, "bindings": bindings, "grants": table}
    if command == "import":
        return import_records(archive, args)
    if command == "setup":
        if args.action == "bind":
            if args.path is None or args.adapter is None or args.approve:
                raise Refusal("binding_requires_path_and_adapter")
            archive.bind(args.project, args.path, args.adapter)
            return {"bound": args.project, "adapter": args.adapter, "collection": "disabled_by_default"}
        if args.path is not None or args.adapter or args.action not in {"hooks", "recover"}:
            raise Refusal("instrumentation_requires_existing_binding")
        return instrument(archive, args.project, "setup" if args.action == "hooks" else "recover", args.approve)
    if command == "uninstall":
        return instrument(archive, args.project, "uninstall", args.approve)
    if command == "enable":
        return activation(archive, args)
    if command == "disable":
        archive.suspend(args.project)
        return {"project": args.project, "collection": "suspended"}
    if command == "consent":
        if args.action == "grant":
            if args.grant or not args.category or not args.until:
                raise Refusal("grant_requires_categories_and_end")
            return archive.grant(args.project, args.category, instant(args.until),
                                 retention=instant(args.retain_until) if args.retain_until else None)
        if not args.grant or args.category or args.until or args.retain_until:
            raise Refusal("revocation_requires_grant_identity")
        archive.revoke(args.project, args.grant)
        return {"revoked": args.grant}
    if command == "delete" or command == "prune":
        selected = [] if command == "prune" else args.event
        facts = [] if command == "prune" else [tuple(pair) for pair in assignments(args.fact)]
        if command == "delete" and not (selected or facts):
            raise Refusal("explicit_deletion_selection_required")
        return archive.remove(args.project, selected, expired=command == "prune", approval=args.approve, facts=facts)
    selected = filters(args.filter)
    if command == "serve":
        if selected:
            raise Refusal("configure_dashboard_filters_in_browser")
        return serve(archive, args.project)
    if command == "export":
        return export(archive, args.project, selected, public=args.public, events=args.event,
                      proposal_id=args.proposal, rules=load_rules(args.rules),
                      approve=args.approve, output=args.output, show=args.show_preview)
    query = Query(archive, args.project, selected)
    if command == "report":
        return query.view(args.view, search=args.search, offset=args.offset, limit=args.limit)
    if command == "propose":
        rules = load_rules(args.rules)
        if bool(args.proposal) != bool(args.disposition):
            raise Refusal("disposition_requires_proposal_identity")
        return disposition(query, args.proposal, args.disposition, rules) if args.proposal else query.proposals(rules)
    if bool(args.event) == bool(args.task_detail):
        raise Refusal("choose_one_inspection_target")
    if args.event:
        check_field("uuid", args.event)
        return [{"id": row["id"], "project": row["project"], "sha256": row["sha256"],
                 "kind": row["event"]["event_type"], "provenance": row["provenance"]}
                for row in query.events if row["id"] == args.event]
    return query.view("tasks", task=args.task_detail)


def load_rules(path):
    return validate_rules(decode(bounded_read(path, 4096))) if path else None


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        result = run(args)
        if result is not None:
            print(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=True))
        return int(args.command == "import" and bool(result.get("refused")))
    except KeyboardInterrupt:
        return 130
    except Refusal as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
    except (OSError, ValueError, RecursionError):
        print(json.dumps({"error": "local_operation_refused"}), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
