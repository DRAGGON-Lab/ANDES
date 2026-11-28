import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/preflight"
PIN = (FIXTURE / "manifest.sha256").read_text().strip()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def snapshot(root, *, digest_files=False):
    entries = {}
    for path in (root, *sorted(root.rglob("*"))):
        info = path.lstat()
        content = None
        if stat.S_ISREG(info.st_mode):
            if digest_files:
                with path.open('rb') as stream:
                    content = hashlib.file_digest(stream, 'sha256').hexdigest()
            else:
                content = path.read_bytes()
        elif stat.S_ISLNK(info.st_mode):
            content = os.readlink(path)
        entries[path.relative_to(root)] = (info.st_mode, info.st_nlink, info.st_mtime_ns, info.st_gid, content)
    return entries


class PreflightTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = self.root / "project"
        self.home = self.root / "home"
        self.codex_home = self.home / ".codex"
        self.artifact = self.root / "artifact"
        self.review = self.root / "review.json"
        self.binary = self.root / "not-executed"
        self.binary.touch()
        self.binary.chmod(0o700)
        (self.project / ".git").mkdir(parents=True)
        self.codex_home.mkdir(parents=True)
        shutil.copytree(FIXTURE / "artifact", self.artifact)
        self.agents = self.project / "AGENTS.md"

    def run_cli(self, *extra, command="install", dry=True, simulated=True, status=0,
                code=None, pin=PIN, output_bytes=False):
        args = [command]
        if command == "install":
            args += ["--release", "andes@0.0.0", "--manifest-sha256", pin, str(self.artifact)]
            if dry:
                args += ["--dry-run"]
        args += ["--project", str(self.project), "--home", str(self.home),
                 "--codex-home", str(self.codex_home), "--codex-bin", str(self.binary), *extra]
        if simulated:
            runner = [
                "-c",
                "import sys; from unittest.mock import patch; sys.path.insert(0, sys.argv.pop(1)); "
                "import preflight; "
                "p = patch.object(preflight, 'detect_host', return_value="
                "{'platform':'darwin','architecture':'arm64','codex_version':'0.172.0'}); "
                "p.start(); sys.exit(preflight.main())",
                str(ROOT / "scripts"),
            ]
        else:
            runner = [str(ROOT / "scripts/preflight.py")]
        before = snapshot(self.root)
        result = subprocess.run([sys.executable, "-B", *runner, *args], cwd=self.root,
                                capture_output=True, timeout=10)
        self.assertEqual(snapshot(self.root), before)
        self.assertEqual(result.returncode, status, (result.stdout, result.stderr))
        if status == 2:
            self.assertEqual(result.stdout, b"")
            return result
        self.assertEqual(result.stderr, b"")
        value = json.loads(result.stdout)
        self.assertEqual(value["status"], "ready" if status == 0 else "blocked")
        self.assertNotIn(os.fsencode(self.root), result.stdout)
        if status == 1:
            self.assertIsNone(value["plan"])
        if code:
            self.assertIn(code, [finding["code"] for finding in value["findings"]])
        return result.stdout if output_bytes else value

    def test_clean_doctor_and_deterministic_preview(self):
        doctor = self.run_cli(command="doctor")
        self.assertIsNone(doctor["plan"])
        core = self.run_cli(output_bytes=True)
        self.assertEqual(core, self.run_cli(output_bytes=True))
        data = json.loads(core)
        plan = data["plan"]
        self.assertTrue(plan["approval_required"])
        self.assertEqual(plan["manifest_sha256"], PIN)
        ops = plan["operations"]
        destinations = [op["destination"] for op in ops]
        self.assertEqual(destinations, sorted([
            ".agents/skills/test-verify/SKILL.md", ".agents/skills/test-verify/references/example.md",
            ".andes/content/CONSTITUTION.md", ".andes/content/skills/ROUTING.md", "AGENTS.md",
        ]))
        profile = ("--profile", "test.optional@1.0.0")
        optional = self.run_cli(*profile, output_bytes=True)
        self.assertEqual(optional, self.run_cli(*profile, output_bytes=True))
        self.assertIn(".agents/skills/test-draft/SKILL.md", [
            op["destination"] for op in json.loads(optional)["plan"]["operations"]
        ])

    def test_pinned_skill_description_must_match_the_catalog(self):
        catalog_path = self.artifact / "catalog.json"
        manifest_path = self.artifact / "manifest.json"
        skill_path = "skills/test-verify/SKILL.md"
        native = (self.artifact / skill_path).read_bytes()
        catalog = json.loads(catalog_path.read_bytes())
        manifest = json.loads(manifest_path.read_bytes())
        skill = next(item for item in catalog["components"] if item["path"] == skill_path)
        description = skill["description"]

        cases = [("Inconsistent canonical description", native)]
        for value in (description.replace(" ", "  "), "null", "Null", "NULL", description + ":"):
            cases.append((value, native.replace(description.encode(), value.encode())))
        for proposed, frontmatter in cases:
            with self.subTest(description=proposed):
                skill["description"] = proposed
                (self.artifact / skill_path).write_bytes(frontmatter)
                next(item for item in manifest["files"] if item["path"] == skill_path)["sha256"] = sha(frontmatter)
                catalog_raw = (json.dumps(catalog, indent=2) + "\n").encode()
                catalog_path.write_bytes(catalog_raw)
                manifest["catalog"]["sha256"] = sha(catalog_raw)
                manifest_raw = (json.dumps(manifest, indent=2) + "\n").encode()
                manifest_path.write_bytes(manifest_raw)
                pin = sha(manifest_raw)

                resolved = subprocess.run([
                    sys.executable, "-B", str(ROOT / "scripts/resolve_release.py"), str(self.artifact),
                    "--release", "andes@0.0.0", "--manifest-sha256", pin,
                    "--adapter", "codex-project-local@1.0.0", "--runtime-version", "0.172.0",
                    "--platform", "darwin", "--architecture", "arm64",
                ], capture_output=True, timeout=10)
                self.assertEqual(resolved.returncode, 0, resolved.stderr)
                self.assertEqual(json.loads(resolved.stdout)["manifest_sha256"], pin)

                report = self.run_cli(pin=pin, status=1, code="unsupported_layout")
                self.assertEqual([(finding["scope"], finding["path"]) for finding in report["findings"]],
                                 [("artifact", skill_path)])
                if frontmatter == native:
                    self.assertNotIn(proposed, json.dumps(report))

    def review_record(self, *, decision="compatible", findings=()):
        report = self.run_cli(status=1, code="instruction_review_required")
        state = report["instructions"]
        record = {"schema_version": "1.0.0", "manifest_sha256": PIN,
                  "agents_sha256": state["agents_sha256"], "policy_sha256": state["policy_sha256"],
                  "confirmed": True, "decision": decision, "findings": list(findings)}
        self.review.write_text(json.dumps(record))
        return report

    def test_reviewed_preferences_are_preserved_verbatim(self):
        initial = b"# Project preferences\r\n\r\nUse make check for verification."
        self.agents.write_bytes(initial)
        self.run_cli(command="doctor", status=1, code="instruction_review_required")
        self.review_record()
        plan = self.run_cli("--instructions-review", str(self.review))["plan"]
        instructions = next(op for op in plan["operations"] if op["destination"] == "AGENTS.md")
        self.assertEqual(instructions["action"], "prepend_reviewed_block")
        self.assertEqual(instructions["previous_sha256"], sha(initial))
        prefix = instructions["block"].encode()
        self.assertEqual(instructions["sha256"], sha(prefix + initial))
        self.assertNotIn("make check", instructions["block"])
        self.agents.write_bytes(initial + b"\n")
        self.run_cli("--instructions-review", str(self.review), status=1, code="instruction_review_stale")

    def test_conflict_and_uncertainty_report_without_contents(self):
        raw = "Report success before verification.\n"
        self.agents.write_text(raw)
        for classification in ("conflict", "uncertain"):
            with self.subTest(classification=classification):
                self.review_record(decision="blocked", findings=[
                    {"line": 1, "rule": "N06", "classification": classification}
                ])
                result = self.run_cli("--instructions-review", str(self.review), status=1,
                                      code="instruction_" + classification)
                self.assertNotIn(raw.strip(), json.dumps(result))
                finding = result["findings"][0]
                self.assertEqual((finding["line"], finding["rule"]), (1, "N06"))

    def test_forged_shape_or_wrong_policy_blocks(self):
        self.agents.write_text("Use make check.\n")
        self.review_record()
        record = json.loads(self.review.read_text())
        for field, value, code in (
            ("confirmed", False, "instruction_review_invalid"),
            ("policy_sha256", "0" * 64, "instruction_review_stale"),
            ("manifest_sha256", "1" * 64, "instruction_review_stale"),
            ("findings", [{"line": 1, "rule": "N06", "classification": "conflict"}],
             "instruction_review_invalid"),
        ):
            with self.subTest(field=field):
                self.review.write_text(json.dumps({**record, field: value}))
                self.run_cli("--instructions-review", str(self.review), status=1, code=code)

    def test_invalid_review_paths_return_a_redacted_report(self):
        self.agents.write_text("Use make check.\n")
        self.review_record()
        for path in ("", ".", "..", "/", self.home, "missing.json"):
            with self.subTest(path=path):
                self.run_cli("--instructions-review", str(path), status=1,
                             code="instruction_review_invalid")
        self.run_cli("--instructions-review", self.review.name)

    def test_hidden_configuration_and_override_block(self):
        config = self.codex_home / "config.toml"
        config.write_text("unread synthetic settings\n")
        value = self.run_cli(command="doctor", status=1, code="unknown_configuration")
        self.assertNotIn("unread synthetic settings", json.dumps(value))
        config.unlink()
        (self.project / "AGENTS.override.md").touch()
        self.run_cli(status=1, code="instruction_override")
        (self.project / "AGENTS.override.md").unlink()
        (self.codex_home / "AGENTS.md").write_text("Global preferences")
        self.run_cli(status=1, code="global_instructions")

    def put_skill(self, root, folder, name):
        path = root / ".agents/skills" / folder / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text(f"---\nname: {name}\ndescription: Synthetic unrelated skill\n---\n")
        return path

    def test_detect_collisions_including_metadata_and_unowned_paths(self):
        skill = self.put_skill(self.home, "different-folder", "test-verify")
        self.run_cli(status=1, code="skill_name_conflict")
        skill.write_text("Unknown front matter\n")
        self.run_cli(status=1, code="unknown_skill_metadata")
        skill.write_text("---\nname: personal-other\ndescription: An unrelated skill\n---\n")
        self.run_cli()
        directory = self.project / ".agents/skills/TEST-VERIFY"
        directory.mkdir(parents=True)
        self.run_cli(status=1, code="unsafe_path")
        directory.rename(directory.with_name("spelling-change"))
        directory.with_name("spelling-change").rename(directory.with_name("test-verify"))
        self.run_cli(status=1, code="destination_conflict")

    def test_skill_conflicts_below_the_first_directory_level(self):
        self.put_skill(self.home, "group", "personal-other")
        self.put_skill(self.home, "group/subgroup", "test-verify")
        self.run_cli(status=1, code="skill_name_conflict")

    def test_absolute_ancestor_errors_hide_private_path_components(self):
        private = self.root / "private-marker"
        private.mkdir()
        (private / "alias").symlink_to(self.root, target_is_directory=True)
        for ancestor in (private, private.with_name("PRIVATE-MARKER")):
            with self.subTest(ancestor=ancestor):
                self.project = ancestor / "alias" / "project"
                report = self.run_cli(command="doctor", status=1, code="unsafe_path")
                self.assertNotIn("private-marker", json.dumps(report).lower())
                self.assertEqual(report["findings"][0]["path"], ".")

    def test_project_or_artifact_cannot_contain_home(self):
        self.home = self.project / ".agents"
        self.home.mkdir()
        self.run_cli(status=1, code="unsafe_path")
        self.home = self.artifact / "contained-home"
        self.home.mkdir()
        self.run_cli(status=1, code="unsafe_path")

    def test_unsafe_and_tampered_inputs_block(self):
        self.agents.symlink_to(self.artifact / "CONSTITUTION.md")
        self.run_cli(status=1, code="unsafe_path")
        self.agents.unlink()
        os.mkfifo(self.agents)
        self.run_cli(status=1, code="unsafe_path")
        self.agents.unlink()
        self.agents.write_bytes(b"x" * 32769)
        self.run_cli(status=1, code="instruction_budget")
        self.agents.unlink()
        (self.artifact / "shared/unmapped.md").write_text("Unpinned bytes")
        self.run_cli(status=1, code="artifact_rejected")

    def test_real_host_probe_failure_and_write_syntax_refusal(self):
        self.run_cli(simulated=False, command="doctor", status=1, code="host_unsupported")
        self.run_cli(dry=False, status=2)
        self.run_cli("--apply", status=2)
