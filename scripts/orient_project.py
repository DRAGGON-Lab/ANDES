"""Index and retrieve local project context through a read-only, bounded interface."""
import sys

sys.dont_write_bytecode = True

import argparse
import hashlib
import json
import os
from pathlib import Path
import re

from jsonschema import Draft202012Validator

from orientation_git import git_observation
from orientation_paths import (
    MAX_DEPTH, MAX_INDEX_BYTES, MAX_SOURCE_BYTES, MAX_SOURCES, MAX_TOTAL_BYTES,
    Project, Refusal, excluded, export_new, external_read, fold, physical_directory, relative, stamp,
)
from orientation_records import summarize
from orientation_sources import (
    CATEGORIES, DOC_DIRS, MAKEFILES, TARGET_METADATA, andes_review, authority_diagnostics, classify, component_file, conventional,
    is_instruction, reference, sections, static_context, within,
)
from resolve_release import parse_json
from validate_task_evidence import structural_errors, task_key

VERSION = "1.0.0"
SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schemas/project-context-v1.schema.json"
SHA = re.compile(r"[0-9a-f]{64}")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
MAX_DIAGNOSTICS = 512
MAX_EXCERPT = 4096
MAX_RETRIEVAL = 20
RECORD_KINDS = {"task_contract", "attempt", "evidence_receipt", "quality_assessment", "handoff",
                "evidence_reference"}


def canonical(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")) + "\n").encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def path_error(error, default):
    if isinstance(error, Refusal):
        return error.code
    if isinstance(error, FileNotFoundError):
        return "source_missing"
    return default


def public_path(path):
    try:
        relative(path)
    except Refusal:
        return None
    return path


class Diagnostics:
    def __init__(self):
        self.items = []
        self.omitted = 0

    def __call__(self, code, **fields):
        if len(self.items) < MAX_DIAGNOSTICS - 1:
            self.items.append({"code": code, **fields})
        else:
            self.omitted += 1

    def result(self, required=()):
        room = MAX_DIAGNOSTICS - 1 - len(required)
        result = [*required, *self.items[:room]]
        omitted = self.omitted + max(0, len(self.items) - room)
        if omitted:
            result.append({"code": "diagnostic_limit", "count": omitted})
        return sorted(result, key=canonical)


def read_control(path, root_info, limit=MAX_SOURCE_BYTES):
    raw = external_read(path, root_info, limit)
    return parse_json(raw, "caller input"), digest(raw)


def validate_bindings(bindings):
    if not isinstance(bindings, dict) or len(bindings) > MAX_SOURCES:
        raise Refusal("invalid_trust_bindings")
    for locator, binding in bindings.items():
        relative(locator)
        if (not isinstance(binding, dict) or set(binding) - {"sha256", "category", "decision", "scope"}
                or not isinstance(binding.get("sha256"), str) or not SHA.fullmatch(binding["sha256"])
                or binding.get("category") not in sorted(CATEGORIES)
                or "decision" in binding and binding["decision"] not in ("accepted", "superseded")
                or "scope" in binding and not isinstance(binding["scope"], str)):
            raise Refusal("invalid_trust_bindings")
        if "scope" in binding:
            relative(binding["scope"], scope=True)


def discover(project, scope, report):
    known = {}
    incomplete = set()
    refused_makefiles = {}

    def visit(parts, *, recursive):
        path = "/".join(parts) or "."
        owner = scope_for_doc(parts, scope) if recursive else path
        try:
            with project.directory(parts) as parent:
                names = project.names(parent, path)
        except (OSError, ValueError) as error:
            code = path_error(error, "unreadable_directory")
            report(code, path=path)
            if code not in {"nested_repository", "source_missing"}:
                incomplete.add(owner)
            return
        for name in names:
            if excluded(name):
                continue
            locator = "/".join([*parts, name])
            if not public_path(locator):
                continue
            selected_child = len(parts) < len(scope) and name == scope[len(parts)]
            if not (recursive or folded_directory(name) or component_file(name)
                    or not parts and conventional(name) or selected_child):
                continue
            try:
                kind = project.target(locator)
            except (OSError, ValueError) as error:
                code = path_error(error, "unreadable_source")
                if conventional(name) or folded_directory(name) or code == "nested_repository" or recursive:
                    report(code, path=locator)
                searchable_directory = recursive or folded_directory(name)
                if name in MAKEFILES:
                    refused_makefiles[locator] = owner
                elif name in TARGET_METADATA or searchable_directory and code != "nested_repository":
                    incomplete.add(owner)
                continue
            if kind == "directory" and name in TARGET_METADATA:
                report("unsupported_target_metadata", path=locator)
                if name in MAKEFILES:
                    refused_makefiles[locator] = owner
                else:
                    incomplete.add(owner)
            elif kind == "directory" and (recursive or folded_directory(name)):
                if len(parts) == MAX_DEPTH:
                    report("depth_limit", path=locator)
                    incomplete.add(owner)
                else:
                    visit([*parts, name], recursive=True)
            elif kind == "file" and (conventional(name) if recursive or not parts else component_file(name)):
                known[locator] = owner
            elif kind == "file":
                project.entries.pop(locator, None)

    visit([], recursive=False)
    for depth in range(1, len(scope) + 1):
        visit(scope[:depth], recursive=False)
    return known, incomplete, refused_makefiles


def folded_directory(name):
    return fold(name) in DOC_DIRS


def scope_for_doc(parts, scope):
    prefix = []
    for name in parts:
        if folded_directory(name):
            break
        prefix.append(name)
    actual = "/".join(prefix) or "."
    return actual if within("/".join(scope) or ".", actual) else "."


def explicit_scope(path, scope):
    parents = path.split("/")[:-1]
    while parents:
        candidate = "/".join(parents)
        if within(scope, candidate):
            return candidate
        parents.pop()
    return "."


def read_sources(project, locations, records, explicit, bindings, report):
    sources, captured, texts, parsed, origins = [], {}, {}, {}, {}
    absent_makefiles = set()
    for position, path in enumerate(sorted(locations, key=lambda name: (name not in explicit, name))):
        if len(sources) >= MAX_SOURCES:
            report("source_count_limit", count=len(locations) - position)
            break
        if project.bytes_read >= MAX_TOTAL_BYTES:
            report("total_byte_limit", count=len(locations) - position)
            break
        try:
            raw, identity = project.read(path)
            text = raw.decode("utf-8")
            if "\0" in text:
                raise Refusal("unsupported_source")
        except (OSError, ValueError) as error:
            code = path_error(error, "unsupported_source" if isinstance(error, UnicodeError)
                              else "unreadable_source")
            report(code, path=path)
            # A missing explicit locator must not shadow an observed Makefile.
            if (code == "source_missing" and path in explicit and path not in project.entries
                    and Path(path).name in MAKEFILES):
                absent_makefiles.add(path)
            continue
        sha = digest(raw)
        record = None
        if path in records:
            try:
                candidate = parse_json(raw, "lifecycle record")
                errors = structural_errors(candidate)
                if not errors and candidate["kind"] in RECORD_KINDS:
                    record = candidate
                else:
                    report("invalid_lifecycle_record", path=path)
            except (ValueError, RecursionError):
                report("invalid_lifecycle_record", path=path)
        category, authority = classify(path, sha, bindings.get(path), record["kind"] if record else None, report)
        source = {
            "id": digest(path.encode()), "path": path, "scope": locations[path], "category": category,
            "sha256": sha, "bytes": len(raw), "selection": "explicit" if path in explicit else "discovered",
            "authority": authority, "sections": sections(text, path, report),
        }
        if authority["basis"] == "caller_digest_binding":
            source["scope"] = bindings[path].get("scope", source["scope"])
        sources.append(source)
        captured[path] = (raw, identity)
        texts[path] = text
        if record is not None:
            if sha in parsed:
                report("duplicate_lifecycle_record", references=[reference(origins[sha]), reference(source)])
            else:
                parsed[sha] = record
                origins[sha] = source
    for path in sorted(bindings.keys() - captured.keys()):
        report("trust_source_unavailable", path=path)
    return sorted(sources, key=lambda item: item["path"]), captured, texts, parsed, origins, absent_makefiles


CONTEXT_RECOMMENDATIONS = {
    "missing_readme": "Locate an existing project overview or propose one in the existing documentation layout.",
    "missing_instructions": "Locate existing guidance that applies to this scope or propose guidance for it.",
    "missing_specification": "Locate the maintained specification for this scope or propose an outline for review.",
    "missing_test_commands": "Locate existing verification instructions or ask the maintainer for a verified command.",
    "missing_project_id": "Supply the existing project UUID or obtain one from the project owner.",
    "missing_task_contract": "Locate the applicable task contract or ask the task owner to provide one.",
    "missing_task_authority": "Obtain independent caller context that binds the applicable accepted task contract.",
    "missing_evidence_context": "Locate existing evidence for the task or ask the owner which evidence is needed.",
}


def context_gaps(scope, project_id, sources, instructions, commands, records, origins, context, lifecycle):
    applicable = {sha: record for sha, record in records.items() if within(scope, origins[sha]["scope"])}
    contracts = {sha: record for sha, record in applicable.items() if record["kind"] == "task_contract"}
    task_pins = {(task_key(record), sha) for sha, record in contracts.items()}
    task_pins.update((task_key(record), record["contract_sha256"]) for record in applicable.values()
                     if record["kind"] in {"attempt", "handoff"})
    if context:
        task_pins = {(task_key(context), context["contract_sha256"])}
    has_contract = any(not context or task_key(record) == task_key(context) for record in contracts.values())
    has_evidence = any(record["kind"] in {"evidence_receipt", "quality_assessment"}
                       and (task_key(record), record["contract_sha256"]) in task_pins
                       for record in applicable.values())
    missing = {
        "missing_readme": not any(Path(item["path"]).name.upper().startswith("README") for item in sources),
        "missing_instructions": not instructions,
        "missing_specification": not any(item["category"] == "specification" for item in sources),
        "missing_test_commands": not commands,
        "missing_project_id": not project_id,
        "missing_task_contract": not has_contract,
        "missing_task_authority": has_contract and lifecycle["contract_binding"] != "bound",
        "missing_evidence_context": bool(task_pins) and not has_evidence,
    }
    diagnostics = [{"code": code, "path": scope} for code, needed in missing.items() if needed]
    actions = [{"status": "recommendation", "diagnostic_code": item["code"], "scope": scope,
                "summary": CONTEXT_RECOMMENDATIONS[item["code"]]} for item in diagnostics]
    return diagnostics, actions


def build_index(args, root, fd):
    scope_parts = relative(args.scope, scope=True)
    if len(args.source) + len(args.record) > MAX_SOURCES:
        raise Refusal("explicit_source_limit")
    root_info = os.fstat(fd)
    controls, control_sha256 = {}, {}
    for key, path in (("bindings", args.bindings), ("validation_context", args.context)):
        if path:
            controls[key], control_sha256[key] = read_control(path, root_info)
    bindings = controls.get("bindings", {})
    validate_bindings(bindings)
    context = controls.get("validation_context")
    if args.context and (structural_errors(context) or context["kind"] != "validation_context"):
        raise Refusal("invalid_validation_context")
    if args.project_id and not UUID.fullmatch(args.project_id):
        raise Refusal("invalid_project_id")
    if args.snapshot_sha256 and not SHA.fullmatch(args.snapshot_sha256):
        raise Refusal("invalid_snapshot_sha256")
    report = Diagnostics()
    project = Project(fd)
    locations, incomplete, refused_makefiles = discover(project, scope_parts, report)
    explicit = set()
    for path in sorted(set(args.source + args.record)):
        try:
            relative(path)
        except Refusal as error:
            report(error.code)
            if error.code == "depth_limit" and Path(path).name in TARGET_METADATA:
                incomplete.add(explicit_scope(path, args.scope))
        else:
            locations.setdefault(path, explicit_scope(path, args.scope))
            explicit.add(path)
    sources, captured, texts, records, origins, absent_makefiles = read_sources(
        project, locations, set(args.record), explicit, bindings, report)
    applicable = [item for item in sources if within(args.scope, item["scope"])]
    instructions = sorted((item for item in applicable if is_instruction(Path(item["path"]).name)
                           or item["category"] == "normative" and "decision" not in item["authority"]),
                          key=lambda item: (item["scope"].count("/") + (item["scope"] != "."),
                                            item["path"]))
    authority_diagnostics(applicable, report)
    metadata_locations = {path: scope for path, scope in locations.items() if path not in absent_makefiles}
    commands = static_context(project, applicable, texts, metadata_locations, incomplete, refused_makefiles, report)
    proposals = andes_review(applicable, texts, report)
    git = git_observation(fd, root, captured)
    lifecycle = summarize(records, origins, context, args.project_id, args.snapshot_sha256, git, report)
    gaps, context_actions = context_gaps(args.scope, args.project_id, applicable, instructions, commands,
                                         records, origins, context, lifecycle)
    inventory = [{"path": source["path"], "sha256": source["sha256"]} for source in sources]
    for path, observed in project.directories.items():
        if project.directory_stamp(path) != observed:
            raise Refusal("entry_changed")
    stable = {
        "scope": args.scope, "sources": sources, "instructions": [reference(item) for item in instructions],
        "test_commands": commands, "task_references": [reference(item) for item in applicable
                                                      if item["category"] == "coordination"],
        "evidence_references": [reference(item) for item in applicable if item["category"] == "evidence"],
        "diagnostics": report.result(gaps), "proposed_actions": proposals + lifecycle["actions"] + context_actions,
        "prerequisites": lifecycle["prerequisites"], "lifecycle": lifecycle,
        "inventory_sha256": digest(canonical(inventory)),
        **({"project_id": args.project_id} if args.project_id else {}),
    }
    return {
        "schema_version": VERSION, "kind": "project_context", "index": stable,
        "index_sha256": digest(canonical(stable)),
        "observations": {
            "git": git, "project": stamp(root_info), "directories": project.directories,
            "entries": project.entries, "sources": {path: identity for path, (_, identity) in captured.items()},
            **({"control_sha256": control_sha256} if control_sha256 else {}),
            **({"caller_snapshot_sha256": args.snapshot_sha256} if args.snapshot_sha256 else {}),
        },
    }


def verify_index(packet):
    schema = json.loads(SCHEMA_PATH.read_bytes())
    if not Draft202012Validator(schema).is_valid(packet):
        raise Refusal("invalid_index")
    indexed, observed = packet["index"], packet["observations"]
    if packet["index_sha256"] != digest(canonical(indexed)):
        raise Refusal("index_digest_mismatch")
    sources = indexed["sources"]
    paths = [item["path"] for item in sources]
    relative(indexed["scope"], scope=True)
    if (paths != sorted(set(paths)) or set(paths) != set(observed["sources"])
            or sum(item["bytes"] for item in sources) > MAX_TOTAL_BYTES
            or indexed["inventory_sha256"] != digest(canonical([
                {"path": item["path"], "sha256": item["sha256"]} for item in sources]))):
        raise Refusal("invalid_index")
    for item in sources:
        relative(item["path"])
        relative(item["scope"], scope=True)
        if item["id"] != digest(item["path"].encode()):
            raise Refusal("invalid_index")
    for path in observed["directories"]:
        relative(path, scope=True)
    for path in observed["entries"]:
        relative(path)


def check_freshness(root, fd, packet, report):
    indexed, observations = packet["index"], packet["observations"]
    project = Project(fd)
    actual = stamp(os.fstat(fd))
    if any(actual[key] != observations["project"][key] for key in ("device", "inode")):
        report("project_replaced", path=".")
        return {}
    captured = {}
    for item in indexed["sources"]:
        path = item["path"]
        try:
            raw, current = project.read(path)
        except FileNotFoundError:
            report("source_removed", references=[reference(item)])
        except (OSError, ValueError):
            report("source_unavailable", references=[reference(item)])
        else:
            before = observations["sources"][path]
            if any(current[key] != before[key] for key in ("device", "inode")):
                report("source_replaced", references=[reference(item)])
            elif digest(raw) != item["sha256"] or current != before:
                report("source_changed", references=[reference(item)])
            else:
                captured[path] = (raw, current)
    if "." not in observations["directories"] and actual != observations["project"]:
        report("directory_changed", path=".")
    for path, before in observations["directories"].items():
        try:
            current = project.directory_stamp(path)
        except (OSError, ValueError):
            current = None
        if current != before:
            report("directory_changed", path=path)
    for path, before in observations["entries"].items():
        if path in observations["sources"]:
            continue
        try:
            project.target(path)
        except (OSError, ValueError):
            pass
        if project.entries.get(path) != before:
            report("target_changed", path=path)
    if not report.items and git_observation(fd, root, captured) != observations["git"]:
        report("git_observation_changed", path=".")
    return captured


def selection(args, packet, captured, status):
    scope = args.scope or packet["index"]["scope"]
    relative(scope, scope=True)
    if not within(packet["index"]["scope"], scope):
        raise Refusal("scope_not_indexed")
    if not 1 <= args.limit <= MAX_RETRIEVAL:
        raise Refusal("invalid_result_limit")
    if len(args.query) > 512 or len(args.source_id) > MAX_RETRIEVAL:
        raise Refusal("query_limit")
    if any(not SHA.fullmatch(identifier) for identifier in args.source_id):
        raise Refusal("exact_source_id_required")
    if args.excerpt and (len(args.source_id) != 1 or status != "current"):
        raise Refusal("current_exact_source_required")
    terms = set(re.findall(r"\w+", args.query.casefold()))
    matches = []
    for item in packet["index"]["sources"]:
        if (not within(scope, item["scope"]) or args.category and item["category"] not in args.category
                or args.source_id and item["id"] not in args.source_id):
            continue
        path_words = set(re.findall(r"\w+", item["path"].casefold()))
        ranked = [
            (len(terms & (path_words | set(re.findall(r"\w+", part.get("heading", "").casefold())))),
             -part["start_line"], part)
            for part in item["sections"]
        ]
        score, _, section = max(ranked, key=lambda part: part[:2])
        if terms and score != len(terms) and not args.source_id:
            continue
        rank = (item["selection"] != "explicit", -len(item["scope"].split("/")) if item["scope"] != "." else 0,
                item["authority"]["status"] != "trusted", -score, item["path"], section["start_line"])
        result = reference(item, section["start_line"], section["end_line"])
        result.update(category=item["category"], scope=item["scope"], authority=item["authority"])
        if args.excerpt:
            raw = captured[item["path"]][0]
            result["excerpt"] = raw[:MAX_EXCERPT].decode("utf-8", errors="ignore")
            result["excerpt_truncated"] = len(raw) > MAX_EXCERPT
            result["excerpt_start_line"] = 1
        matches.append((rank, result))
    if args.source_id and {result["source_id"] for _, result in matches} != set(args.source_id):
        raise Refusal("source_not_eligible")
    return [item[1] for item in sorted(matches, key=lambda item: item[0])[:args.limit]]


def retrieve(args, root, fd):
    report = Diagnostics()
    packet, _ = read_control(args.index, os.fstat(fd), MAX_INDEX_BYTES)
    verify_index(packet)
    captured = check_freshness(root, fd, packet, report)
    status = "stale" if report.items else "current"
    code = 0
    try:
        if any(item["code"] == "project_replaced" for item in report.items):
            raise Refusal("index_project_mismatch")
        matches = selection(args, packet, captured, status)
    except Refusal as error:
        report(error.code)
        matches, code = [], 1
    return {
        "schema_version": VERSION, "kind": "project_context_retrieval", "status": status,
        "external_controls": "not_revalidated", "execution_authority": "not_assessed",
        "index_sha256": packet["index_sha256"], "diagnostics": report.result(), "results": matches,
    }, code


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    index = commands.add_parser("index", allow_abbrev=False)
    index.add_argument("--project", required=True, type=Path)
    index.add_argument("--scope", default=".")
    index.add_argument("--source", action="append", default=[])
    index.add_argument("--bindings", type=Path)
    index.add_argument("--record", action="append", default=[])
    index.add_argument("--context", type=Path)
    index.add_argument("--project-id")
    index.add_argument("--snapshot-sha256")
    index.add_argument("--export", type=Path)
    retrieve_parser = commands.add_parser("retrieve", allow_abbrev=False)
    retrieve_parser.add_argument("--project", required=True, type=Path)
    retrieve_parser.add_argument("--index", required=True, type=Path)
    retrieve_parser.add_argument("--scope")
    retrieve_parser.add_argument("--source-id", action="append", default=[])
    retrieve_parser.add_argument("--category", action="append", default=[], choices=sorted(CATEGORIES))
    retrieve_parser.add_argument("--query", default="")
    retrieve_parser.add_argument("--limit", default=5, type=int)
    retrieve_parser.add_argument("--excerpt", action="store_true")
    return parser.parse_args()


def main():
    args = parse_args()
    root = args.project.absolute()
    rc = 0
    try:
        if root == Path("/"):
            raise Refusal("unsafe_path")
        with physical_directory(root) as fd:
            if args.command == "index":
                result = build_index(args, root, fd)
                raw = canonical(result)
                if len(raw) > MAX_INDEX_BYTES:
                    raise Refusal("index_size_limit")
                if args.export:
                    export_new(args.export, os.fstat(fd), raw)
            else:
                result, rc = retrieve(args, root, fd)
                raw = canonical(result)
    except (OSError, ValueError, RecursionError) as error:
        raw = canonical({"schema_version": VERSION, "status": "blocked", "diagnostics": [{
            "code": error.code if isinstance(error, Refusal) else "unreadable_or_invalid_input"}]})
        rc = 1
    sys.stdout.buffer.write(raw)
    return rc


if __name__ == "__main__":
    sys.exit(main())
