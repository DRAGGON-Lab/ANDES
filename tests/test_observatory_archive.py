"""Archive contracts exercised through real SQLite transactions."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4

from observatory.archive import Archive
from observatory.contracts import Refusal, encode, parse_event, stamp


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name).resolve() / "archive"
        self.time = datetime(2026, 12, 1, tzinfo=timezone.utc)
        self.archive = Archive.init(self.directory, "live", clock=lambda: self.time)
        self.project = str(uuid4())
        self.project_path = Path(temp.name).resolve() / "project"
        self.project_path.mkdir()
        (self.project_path / ".git").mkdir()
        self.archive.bind(self.project, self.project_path, "manual")
        self.grant = self.archive.grant(self.project, ["turn_completed"],
                                        self.time + timedelta(days=2))
        self.archive.activate(self.project, self.grant["consent_ref"], institutional_pin="a" * 64)

    def event(self, **fields):
        return encode({
            "schema_version": "2.0.0", "dataset": "live", "access": "controlled",
            "event_id": str(uuid4()), "project_id": self.project,
            **{key: self.grant[key] for key in ("consent_ref", "collector", "policy_sha256", "retention_until")},
            "recorded_at": stamp(self.time), "observation_time": {"at": stamp(self.time)},
            "source": {"kind": "unknown", "reason": "not_observed"},
            "session_id": str(uuid4()), "turn_id": str(uuid4()), "task": {"kind": "unlinked"},
            "event_type": "turn_completed", "provenance": "observed",
            "data": {"observed": {"outcome": "succeeded"}}, **fields,
        })

    def test_version_and_exact_retry(self):
        raw = self.event()
        self.assertEqual(self.archive.admit([raw, raw]), 1)
        self.assertEqual(self.archive.admit([raw]), 0)
        for attempt in (raw + b" ", self.event(schema_version="3.0.0"),
                        self.event(consent_ref=str(uuid4())), self.event(debug_prompt="private canary")):
            with self.assertRaises(Refusal):
                self.archive.admit([attempt])
        self.assertEqual([row.raw for row in self.archive.events([self.project])], [raw])

    def test_lineage_delete_and_replay(self):
        root = str(uuid4())
        parent = self.event(state={"kind": "root", "state_id": root})
        child = self.event(state={"kind": "child", "state_id": str(uuid4()),
                                  "parent": {"project_id": self.project, "state_id": root}})
        with self.assertRaises(Refusal):
            self.archive.admit([child])
        self.archive.admit([child, parent])
        identity = parse_event(parent).event["event_id"]
        preview = self.archive.remove(self.project, [identity])
        self.assertEqual(len(preview["records"]), 2)
        with self.assertRaises(Refusal):
            self.archive.remove(self.project, [identity], approval="0" * 64)
        self.archive.remove(self.project, [identity], approval=preview["sha256"])
        self.assertFalse(self.archive.events([self.project]))
        with self.assertRaises(Refusal):
            self.archive.admit([parent])

    def test_suspension_revocation_and_expiry(self):
        self.archive.admit([self.event()])
        self.archive.suspend(self.project)
        with self.assertRaises(Refusal):
            self.archive.admit([self.event()])
        self.assertEqual(len(self.archive.events([self.project])), 1)
        self.archive.revoke(self.project, self.grant["consent_ref"])
        self.assertFalse(self.archive.events([self.project]))
        second = self.archive.grant(self.project, ["turn_completed"], self.time + timedelta(hours=1))
        self.archive.activate(self.project, second["consent_ref"], institutional_pin="a" * 64)
        self.grant = second
        self.archive.admit([self.event()])
        self.time += timedelta(hours=1)
        self.assertFalse(self.archive.events([self.project]))
        self.assertEqual(len(self.archive.remove(self.project, [], expired=True)["records"]), 2)

    def test_existing_storage_permissions(self):
        self.directory.chmod(0o755)
        with self.assertRaises(Refusal):
            Archive(self.directory)
        self.directory.chmod(0o700)
        with self.assertRaises(Refusal):
            Archive.init(self.project_path / "in-repo", "live")

    def test_batches_are_atomic_under_contention(self):
        raw = self.event()
        with ThreadPoolExecutor(max_workers=8) as workers:
            counts = list(workers.map(lambda _: self.archive.admit([raw]), range(16)))
        self.assertEqual(sum(counts), 1)
        pending = self.event()
        with self.assertRaises(Refusal):
            self.archive.admit([pending, raw + b" "])
        self.assertEqual([record.raw for record in self.archive.events([self.project])], [raw])

    def test_uncommitted_writer_exit_rolls_back(self):
        raw = self.event()
        self.archive.admit([raw])
        child = (
            "import os, sqlite3, sys; c=sqlite3.connect(sys.argv[1]); "
            "c.execute('BEGIN IMMEDIATE'); c.execute('UPDATE events SET raw=?', (b\"partial\",)); os._exit(27)"
        )
        process = subprocess.run([sys.executable, "-c", child, str(self.archive.file)], timeout=5)
        self.assertEqual(process.returncode, 27)
        self.assertEqual([record.raw for record in self.archive.events([self.project])], [raw])
        self.archive.admit([self.event()])
        self.assertFalse(self.archive.file.with_suffix(".sqlite3-journal").exists())

    def test_reconstructs_projection_from_exact_bytes(self):
        raw = self.event()
        self.archive.admit([raw])
        with self.archive.connection(write=True) as db:
            db.execute("UPDATE events SET state_id='tampered', parent_id=NULL")
        with self.assertRaises(Refusal):
            self.archive.events([self.project])
        plan = self.archive.reconstruct()
        self.assertEqual(len(plan["changes"]), 1)
        with self.assertRaises(Refusal):
            self.archive.reconstruct("0" * 64)
        self.archive.reconstruct(plan["sha256"])
        self.assertEqual(self.archive.events([self.project])[0].raw, raw)

    def test_expired_parent_hides_newer_grant_descendant(self):
        first = self.archive.grant(self.project, ["turn_completed"], self.time + timedelta(hours=1))
        self.archive.activate(self.project, first["consent_ref"], institutional_pin="a" * 64)
        self.grant = first
        state = str(uuid4())
        parent = self.event(state={"kind": "root", "state_id": state})
        self.archive.admit([parent])
        second = self.archive.grant(self.project, ["turn_completed"], self.time + timedelta(hours=2))
        self.archive.activate(self.project, second["consent_ref"], institutional_pin="b" * 64)
        self.grant = second
        child = self.event(state={"kind": "child", "state_id": str(uuid4()),
                                  "parent": {"project_id": self.project, "state_id": state}})
        self.archive.admit([child])
        self.assertEqual(len(self.archive.events([self.project])), 2)
        self.time += timedelta(hours=1)
        self.assertFalse(self.archive.events([self.project]))
        with self.assertRaises(Refusal):
            self.archive.admit([self.event(state={"kind": "root", "state_id": state})])
        plan = self.archive.remove(self.project, [], expired=True)
        self.assertEqual(len(plan["records"]), 2)
        self.archive.remove(self.project, [], expired=True, approval=plan["sha256"])
        with self.assertRaises(Refusal):
            self.archive.admit([child])

    def test_case_alias_of_managed_namespace_refused(self):
        protected = self.directory.parent / ".andes"
        protected.mkdir()
        with self.assertRaises(Refusal):
            Archive.init(protected.with_name(".AnDeS") / "observations", "live")

    def test_deleting_parent_authority_physically_removes_dependants(self):
        from observatory.contracts import digest

        categories = ["a31_metadata", "lineage_metadata", "turn_completed"]
        self.grant = self.archive.grant(self.project, categories, self.time + timedelta(days=2))
        self.archive.activate(self.project, self.grant["consent_ref"], institutional_pin="a" * 64)
        ancestry = []
        endpoints = []
        records = []
        for name in ("parent-task", "child-task"):
            contract, attempt = digest(encode(name)), digest(encode([name, "attempt"]))
            task = {"task_id": name, "contract_sha256": contract, "attempt_id": "attempt-one",
                    "attempt_sha256": attempt}
            name_key = "/".join(task.values())
            facts = {"project_id": self.project, **task, "source": {"kind": "unknown", "reason": "not_observed"}}
            self.archive.store_facts(self.project, [
                ("task_contract", contract, contract, {}),
                ("binding", name_key, digest(encode(facts)), {**facts, "requires": [contract]}),
            ], category="a31_metadata")
            endpoints.append({key: facts[key] for key in ("project_id", "task_id", "contract_sha256")})
            state = {"kind": "root", "state_id": str(uuid4())}
            if ancestry:
                state |= {"kind": "child", "parent": {"project_id": self.project, "state_id": ancestry[-1]}}
            ancestry.append(state["state_id"])
            records.append(self.event(task={"kind": "linked", **task}, state=state))
        parent, child = endpoints
        relation = {"child": child, "parent": parent, "requires": [item["contract_sha256"] for item in endpoints]}
        pin = digest(encode(relation))
        self.archive.store_facts(self.project, [("parent", "parent-authority", pin, relation)], category="lineage_metadata")
        self.assertEqual(self.archive.admit(records), 2)
        plan = self.archive.remove(self.project, [], facts=[("parent", "parent-authority")])
        child = parse_event(records[1])
        self.assertEqual([row["id"] for row in plan["records"]], [child.key[1]])
        self.archive.remove(self.project, [], facts=[("parent", "parent-authority")], approval=plan["sha256"])
        with self.archive.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM events").fetchone()[0], 1)
        with self.assertRaises(Refusal):
            self.archive.admit([records[1]])

    def test_project_cannot_bind_new_adapter_through_same_inode(self):
        alias = self.project_path.with_name(self.project_path.name.upper())
        if not alias.is_dir():
            self.skipTest("case-sensitive project filesystem")
        self.assertTrue(self.project_path.samefile(alias))
        with self.assertRaisesRegex(Refusal, "project_path_already_bound"):
            self.archive.bind(str(uuid4()), alias, "exec-json")

    def test_review_duration_does_not_match_different_provenance_channels(self):
        from observatory.analytics import Query

        self.grant = self.archive.grant(self.project, ["review_requested", "review_result"],
                                        self.time + timedelta(hours=1))
        self.archive.activate(self.project, self.grant["consent_ref"], institutional_pin="a" * 64)
        review_id = str(uuid4())
        requested = self.event(event_type="review_requested", data={"observed": {"review_id": review_id}})
        self.time += timedelta(seconds=10)
        simulated = self.event(event_type="review_result", provenance="simulated",
                               data={"simulated": {"review_id": review_id, "outcome": "clear"}})
        self.archive.admit([requested, simulated])

        def review_metric():
            return next(m for m in Query(self.archive, [self.project]).metrics() if m["id"] == "review_duration")

        result = review_metric()
        self.assertIsNone(result["value"])
        self.assertEqual((result["eligible"], result["measured"]), (2, 0))
        observed = self.event(event_type="review_result", data={"observed": {"review_id": review_id, "outcome": "clear"}})
        self.archive.admit([observed])
        result = review_metric()
        self.assertEqual((result["value"], result["provenance"]), (10000, ["observed"]))
