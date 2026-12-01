from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from observatory.archive import Archive
from observatory.contracts import EVENT_TYPES, encode, stamp
from observatory.native import NativeProjection, consume_exec


class NativeTest(unittest.TestCase):
    def test_normalized_stream_retries_and_discards_unselected_native_fields(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root).resolve()
            project_path = root / "project"
            project_path.mkdir()
            (project_path / ".git").mkdir()
            archive = Archive.init(root / "archive", "live")
            project = str(uuid4())
            archive.bind(project, project_path, "exec-json")
            from datetime import timedelta
            grant = archive.grant(project, EVENT_TYPES, archive.now() + timedelta(hours=1))
            archive.activate(project, grant["consent_ref"], institutional_pin="a" * 64)
            run = str(uuid4())
            stream = b"".join(map(encode, [
                {"type": "thread.started", "thread_id": "private canary thread"},
                {"type": "turn.started", "prompt": "private canary prompt"},
                {"type": "item.completed", "item": {"type": "command_execution", "id": "private canary item",
                 "status": "completed", "exit_code": 0, "command": "private canary command",
                 "aggregated_output": "private canary output"}},
                {"type": "turn.completed", "usage": {"input_tokens": 30, "cached_input_tokens": 5,
                 "output_tokens": 10, "reasoning_output_tokens": 4, "custom": "private canary usage"}},
            ]))
            results = consume_exec(archive, project, project_path, run, BytesIO(stream))
            self.assertEqual(results["admitted"], 8)
            repeated = consume_exec(archive, project, project_path, run, BytesIO(stream))
            self.assertEqual(repeated["admitted"], 0)
            self.assertEqual(repeated["refused"], 0)
            self.assertNotIn(b"private canary", archive.file.read_bytes())

    def test_malformed_bounded_lines_and_native_keys(self):
        now = lambda: datetime(2026, 12, 1, tzinfo=timezone.utc)
        projection = NativeProjection(lambda *args: "f" * 64, {"event_types": EVENT_TYPES,
            "project_id": str(uuid4()), "consent_ref": str(uuid4()), "collector": {"id": str(uuid4()), "version": "1.0.0"},
            "policy_sha256": "0" * 64, "retention_until": stamp(now())}, now)
        self.assertFalse(projection.exec_event({"type": ["private canary"]}))

    def test_malformed_line_does_not_attach_later_turn_to_previous_boundary(self):
        from datetime import timedelta

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            project_path = root / "project"
            project_path.mkdir()
            (project_path / ".git").mkdir()
            archive = Archive.init(root / "archive", "live")
            project, run = str(uuid4()), str(uuid4())
            archive.bind(project, project_path, "exec-json")
            grant = archive.grant(project, EVENT_TYPES, archive.now() + timedelta(hours=1))
            archive.activate(project, grant["consent_ref"], institutional_pin="a" * 64)
            prefix = [encode({"type": "thread.started", "thread_id": "selected test"}),
                      encode({"type": "turn.started"})]
            malformed = b"x" * (64 * 1024 + 10) + b"\n"
            second_turn = [encode({"type": "turn.started"}),
                           encode({"type": "turn.completed", "usage": {"input_tokens": 23}})]
            counts = consume_exec(archive, project, project_path, run, BytesIO(b"".join([*prefix, malformed, *second_turn])))
            self.assertEqual(counts["refused"], 1)
            events = [record.event for record in archive.events([project])]
            starts = [row["turn_id"] for row in events if row["event_type"] == "turn_started"]
            terminal = next(row for row in events if row["event_type"] == "turn_completed")
            self.assertEqual(len(set(starts)), 2)
            self.assertEqual(terminal["turn_id"], starts[-1])
