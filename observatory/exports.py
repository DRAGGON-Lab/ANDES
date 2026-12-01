"""Exact-byte export review and exclusive publication to an operator-owned directory."""
import base64
from dataclasses import dataclass
import hmac
from pathlib import Path
from types import SimpleNamespace

from validate_experience import check_public_export

from .analytics import Query
from .contracts import MAX_EVENTS, TRANSACTION_BYTES, Refusal, check_field, digest, encode, require_clean
from .proposals import sanitized_proposal
from .storage import private_directory, write_new


@dataclass(frozen=True)
class Export:
    data: bytes
    manifest: dict


def preview(query, *, public=False, events=(), proposal_id=None, rules=None):
    if bool(events) == bool(proposal_id):
        raise Refusal("explicit_export_selection_required")
    if proposal_id:
        check_field("sha256", proposal_id)
        row = next((entry for entry in query.proposals(rules) if entry["id"] == proposal_id), None)
        if row is None:
            raise Refusal("proposal_unavailable_under_filter")
        document = {"schema_version": "1.0.0", "kind": "andes.observatory.proposal", "proposal": sanitized_proposal(row)}
        selected = [proposal_id]
        scan = [(digest(encode(document)), {"access": "public", "project_id": None, "proposal": document})]
    else:
        if not 0 < len(events) <= MAX_EVENTS or len(set(events)) != len(events) or len(query.selection) != 1:
            raise Refusal("export_requires_one_project_and_unique_event_ids")
        for event in events:
            check_field("uuid", event)
        allowed = {row["id"]: row["sha256"] for row in query.events}
        if not set(events) <= allowed.keys():
            raise Refusal("export_event_unavailable_under_filter")
        records = [record for record in query.archive.events(query.selection)
                   if allowed.get(record.key[1]) == record.sha256 and record.key[1] in events]
        records.sort(key=lambda record: record.key[1])
        if len(records) != len(events) or sum(len(record.raw) for record in records) > TRANSACTION_BYTES:
            raise Refusal("export_selection_or_size_changed")
        document = {"schema_version": "1.0.0", "kind": "andes.observatory.events", "encoding": "base64",
                    "records": [{"sha256": record.sha256, "bytes": base64.b64encode(record.raw).decode("ascii")}
                                for record in records]}
        selected = [record.sha256 for record in records]
        scan = [(record.sha256, record.event) for record in records]
    document["access"] = "public" if public else "controlled"
    if public:
        errors = set()
        checks = SimpleNamespace(public_approvals={(value["project_id"], pin) for pin, value in scan})
        check_public_export(scan, checks, errors)
        require_clean(errors)
    data = encode(document)
    return Export(data, {"sha256": digest(data), "bytes": len(data), "public": public,
                         "kind": document["kind"], "selected": selected})


def export(archive, projects, filters, *, public=False, events=(), proposal_id=None, rules=None,
           approve=None, output=None, show=False):
    if (approve is None) != (output is None):
        raise Refusal("export_output_and_approval_required_together")
    if approve is not None and show:
        raise Refusal("show_preview_during_preview_only")
    # A short writer reservation makes revocation, expiry-driven pruning and
    # deletion wait while an approved snapshot is checked and published.
    if approve is not None:
        with archive.connection(write=True):
            query = Query(archive, projects, filters)
            plan = preview(query, public=public, events=events, proposal_id=proposal_id, rules=rules)
            if not hmac.compare_digest(approve, plan.manifest["sha256"]):
                raise Refusal("stale_export_approval")
            output = Path(output)
            directory = private_directory(output.parent)
            if directory == archive.directory or directory.is_relative_to(archive.directory):
                raise Refusal("export_requires_separate_custody")
            write_new(output, plan.data)
            return {**plan.manifest, "written": True}
    plan = preview(Query(archive, projects, filters), public=public, events=events, proposal_id=proposal_id, rules=rules)
    result = dict(plan.manifest)
    if show:
        result["exact_utf8"] = plan.data.decode("ascii")
    return result
