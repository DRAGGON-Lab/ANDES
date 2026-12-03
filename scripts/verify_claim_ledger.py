"""Check a project claim ledger against explicit operator pins and local sources."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Resource

from orientation_paths import Project, external_read, physical_directory
from resolve_release import parse_json
from validate_task_evidence import FORMAT, MAX_RECORD_BYTES, REGISTRY, SCHEMAS, diagnostic

SCHEMA = json.loads((SCHEMAS / "claim-ledger-v1.schema.json").read_bytes())
LEDGER_REGISTRY = REGISTRY.with_resource(SCHEMA["$id"], Resource.from_contents(SCHEMA))


def schema_diagnostics(document, definition):
    validator = Draft202012Validator(
        {"$ref": f"{SCHEMA['$id']}#/$defs/{definition}"},
        registry=LEDGER_REGISTRY,
        format_checker=FORMAT,
    )
    paths = {"/".join(map(str, error.absolute_path)) for error in validator.iter_errors(document)}
    return [diagnostic("invalid_structure", f"{definition}/{path}".rstrip("/"))
            for path in sorted(paths)]


def read_verified_source(project, reference, pin):
    if reference["availability"] != "available":
        return reference["availability"], None
    if reference["access"] == "controlled":
        return "controlled_source", None
    if pin is None or pin["reference"] != reference:
        return "source_pin_mismatch", None

    artifact = reference.get("artifact")
    if ("artifact_path" in pin) != (artifact is not None):
        return "artifact_path_mismatch", None

    try:
        raw, _ = project.read(pin["record_path"])
        if sha256(raw).hexdigest() != reference["evidence_sha256"]:
            return "source_digest_mismatch", None
        if artifact is not None:
            if pin["artifact_path"] != pin["record_path"]:
                raw, _ = project.read(pin["artifact_path"])
            if sha256(raw).hexdigest() != artifact["sha256"]:
                return "artifact_digest_mismatch", None
        text = raw.decode("utf-8")
        if "\0" in text:
            return "source_not_text", None
    except UnicodeError:
        return "source_not_text", None
    except (OSError, ValueError):
        return "source_unreadable", None
    return "verified", text


def check_claims(claims, source_lines, diagnostics):
    for claim_id, claim in sorted(claims.items()):
        location = f"claims/{claim_id}"
        supporting, contradictory = claim["supporting"], claim["contradictory"]
        if any(item in contradictory for item in supporting):
            diagnostics.append(diagnostic("conflicting_citation_roles", location))

        expected = "unsupported"
        if supporting:
            expected = "contested" if contradictory else "supported"
        if claim["status"] != expected:
            diagnostics.append(diagnostic("claim_status_mismatch", f"{location}/status"))
        if expected != "supported":
            diagnostics.append(diagnostic(f"{expected}_claim", location))

        for role in ("supporting", "contradictory"):
            for index, citation in enumerate(claim[role]):
                citation_location = f"{location}/{role}/{index}"
                lines = source_lines.get(citation["source_id"])
                if lines is None:
                    diagnostics.append(diagnostic("citation_source_unverified", citation_location))
                    continue
                first = citation["first_line"] - 1
                excerpt = citation["excerpt"]
                if "\n".join(lines[first:first + excerpt.count("\n") + 1]) != excerpt:
                    diagnostics.append(diagnostic("citation_excerpt_mismatch", citation_location))


def check_searches(searches, texts, diagnostics):
    searchable = {source_id: text.casefold() for source_id, text in texts.items()}
    for search_id, search in sorted(searches.items()):
        location = f"searches/{search_id}"
        corpus = search["corpus"]
        if any(source_id not in searchable for source_id in corpus):
            diagnostics.append(diagnostic("search_corpus_unverified", location))
            continue
        query = search["query"].casefold()
        matches = {source_id for source_id in corpus if query in searchable[source_id]}
        if matches != set(search["matches"]):
            diagnostics.append(diagnostic("search_matches_mismatch", location))


def verify(project, ledger, pins):
    diagnostics = schema_diagnostics(ledger, "ledger") + schema_diagnostics(pins, "operator_pins")
    if diagnostics:
        return {"structure": "invalid", "review_ready": False, "diagnostics": diagnostics}

    statuses, texts = {}, {}
    source_pins = pins["sources"]
    if ledger["project_id"] != pins["project_id"]:
        diagnostics.append(diagnostic("project_pin_mismatch", "operator_pins/project_id"))
        source_pins = {}

    for source_id, reference in sorted(ledger["sources"].items()):
        status, text = read_verified_source(project, reference, source_pins.get(source_id))
        statuses[source_id] = status
        if status == "verified":
            texts[source_id] = text
        elif status not in {"missing", "unverified", "controlled_source"}:
            diagnostics.append(diagnostic(status, f"sources/{source_id}"))

    source_lines = {source_id: text.splitlines() for source_id, text in texts.items()}
    check_claims(ledger["claims"], source_lines, diagnostics)
    check_searches(ledger["searches"], texts, diagnostics)
    return {
        "structure": "valid",
        "review_ready": not diagnostics,
        "project_id": ledger["project_id"],
        "claims": {claim_id: claim["status"] for claim_id, claim in ledger["claims"].items()},
        "references": ledger["sources"],
        "source_verification": statuses,
        "diagnostics": diagnostics,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--ledger", required=True, help="ledger path relative to the project")
    parser.add_argument("--source-pins", type=Path, required=True, help="trusted file outside the project")
    args = parser.parse_args()
    location = "project"
    try:
        with physical_directory(args.project.absolute()) as directory:
            project = Project(directory)
            location = "ledger"
            ledger_bytes, _ = project.read(args.ledger)
            ledger = parse_json(ledger_bytes, location)
            location = "operator_pins"
            pin_bytes = external_read(args.source_pins, os.fstat(directory), MAX_RECORD_BYTES)
            pins = parse_json(pin_bytes, location)
            result = verify(project, ledger, pins)
            result["ledger_sha256"] = sha256(ledger_bytes).hexdigest()
            result["source_pins_sha256"] = sha256(pin_bytes).hexdigest()
    except (OSError, ValueError, RecursionError):
        result = {
            "structure": "invalid",
            "review_ready": False,
            "diagnostics": [diagnostic("input_refused", location)],
        }
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["review_ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
