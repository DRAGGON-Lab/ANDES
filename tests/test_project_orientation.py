"""Observable A3.2 CLI acceptance checks against disposable projects."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from jsonschema import Draft202012Validator

REPO = Path(__file__).resolve().parents[1]
CLI = REPO / "scripts/orient_project.py"
RECORDS = REPO / "tests/fixtures/task-evidence"
PROJECT_ID = "f8045dcc-cdc2-4a3b-b54a-ab91f815bf09"


def snapshot(root):
    result = {}
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        target = os.readlink(path) if path.is_symlink() else (
            path.read_bytes() if path.is_file() else None)
        result[path.relative_to(root).as_posix()] = (
            info.st_mode, info.st_ino, info.st_nlink, info.st_mtime_ns, info.st_ctime_ns, target)
    return result


class OrientationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.project = self.base / "project"
        self.project.mkdir()
        self.index = self.base / "orientation.json"

    def write(self, path, content):
        target = self.project / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode() if isinstance(content, str) else content)
        return target

    def command(self, mode="index", *args, code=0, root=None):
        result = subprocess.run(
            [sys.executable, "-B", str(CLI), mode, "--project", str(root or self.project), *map(str, args)],
            text=True, capture_output=True, timeout=15, check=False)
        self.assertEqual(result.returncode, code, result.stderr or result.stdout[:3000])
        return json.loads(result.stdout)

    def export(self, *args):
        result = self.command("index", "--export", self.index, *args)
        self.assertEqual(result, json.loads(self.index.read_bytes()))
        schema = json.loads((REPO / "schemas/project-context-v1.schema.json").read_bytes())
        Draft202012Validator(schema).validate(result)
        return result

    def retrieve(self, *args, code=0, root=None):
        return self.command("retrieve", "--index", self.index, *args, code=code, root=root)

    def git(self, *args):
        return subprocess.run(["git", "-C", self.project, *args], check=True,
                              text=True, capture_output=True).stdout.strip()

    def codes(self, result):
        return {item["code"] for item in result.get("diagnostics", result["index"]["diagnostics"]
                                                   if "index" in result else [])}

    def test_mixed_layout_reproducible_and_selective(self):
        self.write("README.md", "# Root overview\n")
        self.write("AGENTS.md", "# Root instruction\n")
        self.write("bench/AGENTS.md", "# Local instruction\n")
        self.write("other/AGENTS.md", "# Irrelevant instruction\n")
        self.write("notes/unusual.rst", "Special method\n==============\n")
        self.write(".andes/state/receipt.json", "PRIVATE-SENTINEL")
        self.write(".agents/skills/review/SKILL.md", "PRIVATE-SENTINEL")
        self.write("bench/protected-data/README.md", "PRIVATE-SENTINEL")
        original = snapshot(self.project)
        opts = ("--scope", "bench", "--source", "notes/unusual.rst")
        first = self.export(*opts)
        self.assertEqual(first, self.command("index", *opts))
        clone = self.base / "copy"
        shutil.copytree(self.project, clone)
        self.assertEqual(first["index_sha256"], self.command("index", *opts, root=clone)["index_sha256"])
        self.assertEqual(original, snapshot(self.project))
        self.assertNotIn("PRIVATE-SENTINEL", json.dumps(first))
        self.assertEqual([item["path"] for item in first["index"]["instructions"]],
                         ["AGENTS.md", "bench/AGENTS.md"])
        result = self.retrieve("--query", "local instruction", "--category", "normative")
        self.assertEqual([item["path"] for item in result["results"]], ["bench/AGENTS.md"])
        self.assertNotIn("excerpt", result["results"][0])

    def test_excerpt_requires_exact_selection_and_current_root(self):
        self.write("README.md", "# Introduction\n" + "é" * 3000)
        self.write("docs/notes.md", "# Notes\n")
        fixture = self.export()
        source = next(item for item in fixture["index"]["sources"] if item["path"] == "README.md")
        self.retrieve("--excerpt", "--query", "introduction", code=1)
        self.retrieve("--excerpt", "--source-id", "README.md", code=1)
        excerpt = self.retrieve("--excerpt", "--source-id", source["id"])["results"][0]["excerpt"]
        self.assertLessEqual(len(excerpt.encode()), 4096)
        copy = self.base / "copy"
        shutil.copytree(self.project, copy)
        self.assertIn("project_replaced", self.codes(self.retrieve(root=copy, code=1)))
        old = self.project / "README.md"
        replacement = self.write("replacement", old.read_bytes())
        replacement.replace(old)
        result = self.retrieve("--excerpt", "--source-id", source["id"], code=1)
        self.assertIn("source_replaced", self.codes(result))
        self.assertNotIn("excerpt", json.dumps(result.get("results", [])))

    def test_retrieval_scope_must_have_been_indexed(self):
        self.write("AGENTS.md", "# Root guidance\n")
        self.write("bench/AGENTS.md", "# Bench guidance\n")
        self.write("bench/sub/AGENTS.md", "# Nested guidance\n")
        self.export("--scope", "bench")
        nested = self.retrieve("--scope", "bench/sub", code=1)
        self.assertIn("scope_not_indexed", self.codes(nested))
        self.assertFalse(nested["results"])
        root = self.retrieve("--scope", ".", "--category", "normative")
        self.assertEqual([item["path"] for item in root["results"]], ["AGENTS.md"])
        same = self.retrieve("--scope", "bench", "--category", "normative")
        self.assertEqual({item["path"] for item in same["results"]}, {"AGENTS.md", "bench/AGENTS.md"})

    def test_changed_removed_and_added_sources(self):
        self.write("README.md", "# Root\n")
        self.write("docs/removed.md", "# Remove me\n")
        self.export()
        self.write("README.md", "# Different content\n")
        (self.project / "docs/removed.md").unlink()
        self.write("docs/added.md", "# Newly available\n")
        result = self.retrieve()
        self.assertEqual(result["status"], "stale")
        self.assertTrue({"source_changed", "source_removed", "directory_changed"} <= self.codes(result))

    def test_bound_authority_and_structural_conflicts(self):
        first = self.write("AGENTS.md", "# Governing instructions\n")
        second = self.write("policy.md", "# Extra instructions\n")
        prior = self.write("docs/decisions/ADR-000.md", "# Prior decision\n")
        self.write("docs/decisions/ADR-001.md", "# Self-proclaimed accepted decision\n")
        self.write("pyproject.toml", '[project]\nversion = "2.0"\n[project.scripts]\napp = "missing:main"\n')
        self.write("Makefile", "check:\n\ttouch should-never-exist\n")
        spec = self.write("project-orientation.json", json.dumps({
            "version": "1.0", "entrypoints": {"run": "missing.py"}, "test_targets": ["absent"],
        }, indent=2))
        binding = self.base / "bindings.json"
        binding.write_text(json.dumps({
            p.relative_to(self.project).as_posix(): {
                "sha256": hashlib.sha256(p.read_bytes()).hexdigest(), "category": category,
                **({"decision": "superseded"} if p == prior else {}),
            } for p, category in ((first, "normative"), (second, "normative"),
                                  (prior, "normative"), (spec, "specification"))
        }))
        value = self.command("index", "--source", "policy.md", "--bindings", binding)
        index = value["index"]
        self.assertTrue({"ambiguous_precedence", "missing_entrypoint", "missing_test_target",
                         "version_mismatch"} <= self.codes(value))
        adr = next(item for item in index["sources"] if item["path"].endswith("ADR-001.md"))
        self.assertEqual(adr["authority"]["status"], "unbound")
        self.assertFalse((self.project / "should-never-exist").exists())
        first.write_text("# Changed instructions\n")
        self.assertIn("trust_digest_mismatch", self.codes(
            self.command("index", "--source", "policy.md", "--bindings", binding)))

    def test_read_boundaries_and_exclusive_export(self):
        self.write("README.md", "# Main\n")
        private = self.write("private/README.md", "DO-NOT-READ")
        self.write("docs/huge.md", b"x" * (256 * 1024 + 1))
        denied = self.write("docs/denied.md", "DO-NOT-READ")
        denied.chmod(0)
        self.addCleanup(denied.chmod, 0o600)
        (self.project / "docs/link.md").symlink_to(private)
        os.link(private, self.project / "docs/hard.md")
        os.mkfifo(self.project / "docs/pipe.md")
        self.write("docs/embedded/.git/HEAD", "metadata")
        self.write("docs/embedded/README.md", "DO-NOT-READ")
        self.write("docs/a/b/c/d/deep.md", "TOO-DEEP")
        result = self.export("--source", "private/README.md", "--source", "docs/embedded/README.md")
        self.assertTrue({"excluded_path", "unsafe_entry", "nested_repository", "source_size_limit",
                         "depth_limit"} <= self.codes(result))
        if os.geteuid() != 0:
            self.assertIn("unreadable_source", self.codes(result))
        rendered = json.dumps(result)
        self.assertNotIn("DO-NOT-READ", rendered)
        self.assertNotIn("TOO-DEEP", rendered)
        original = self.index.read_bytes()
        self.command("index", "--export", self.index, code=1)
        self.command("index", "--export", self.project / "new.json", code=1)
        alias = self.base / "alias"
        alias.symlink_to(self.project, target_is_directory=True)
        self.command("index", "--export", alias / "new.json", code=1)
        self.assertEqual(self.index.read_bytes(), original)
        self.assertFalse((self.project / "new.json").exists())

    def test_restricted_location_variants_are_excluded_from_explicit_access(self):
        self.write("README.md", "# Public\n")
        restricted = ("secret", "credential", "secret-notes", "credential_store",
                      "secrets-store", "credentials_data", "restricted-data", "protected-results",
                      "restricted_exports", "protected Results", "held-out-evaluation",
                      "dataset-local", "raw_data-backup", "installer-state-old")
        public = self.write("secretary/README.md", "# Public team notes\n")
        public_path = public.relative_to(self.project).as_posix()
        paths = []
        for name in restricted:
            path = f"{name}/README.md"
            self.write(path, "PRIVATE-CANARY")
            paths.append(path)
        before = snapshot(self.project)
        packet = self.export("--source", public_path,
                             *(arg for path in paths for arg in ("--source", path)))
        self.assertEqual([item["path"] for item in packet["index"]["sources"]], ["README.md", public_path])
        public_source = next(item for item in packet["index"]["sources"] if item["path"] == public_path)
        self.assertEqual(self.retrieve("--source-id", public_source["id"], "--excerpt")["status"], "current")
        self.assertNotIn("PRIVATE-CANARY", json.dumps(packet))
        for name in restricted:
            with self.subTest(scope=name):
                result = self.command("index", "--scope", name, code=1)
                self.assertIn("excluded_path", self.codes(result))
        for path in paths:
            source_id = hashlib.sha256(path.encode()).hexdigest()
            result = self.retrieve("--source-id", source_id, "--excerpt", code=1)
            self.assertIn("source_not_eligible", self.codes(result))
        self.assertEqual(snapshot(self.project), before)

    def test_password_and_token_names_are_excluded_as_files_and_directories(self):
        self.write("README.md", "# Public\n")
        restricted_files = ("passwords.txt", "api_keys.md")
        restricted_dirs = ("password", "passwords", "password-local", "passphrases",
                           "access-token_notes", "tokens")
        for path in restricted_files:
            self.write(path, "PRIVATE-CANARY")
        for directory in restricted_dirs:
            self.write(f"{directory}/README.md", "PRIVATE-CANARY")
        paths = (*restricted_files, *(f"{directory}/README.md" for directory in restricted_dirs))
        before = snapshot(self.project)
        self.assertEqual([item["path"] for item in self.command()["index"]["sources"]], ["README.md"])
        packet = self.export(*(arg for path in paths for arg in ("--source", path)))
        self.assertEqual([item["path"] for item in packet["index"]["sources"]], ["README.md"])
        self.assertNotIn("PRIVATE-CANARY", json.dumps(packet))
        for directory in restricted_dirs:
            refused = self.command("index", "--scope", directory, code=1)
            self.assertIn("excluded_path", self.codes(refused))
        for path in restricted_files:
            item_id = hashlib.sha256(path.encode()).hexdigest()
            self.assertIn("source_not_eligible", self.codes(self.retrieve("--source-id", item_id, "--excerpt", code=1)))
        self.assertEqual(snapshot(self.project), before)

    def test_default_ssh_key_names_and_private_key_headers_are_refused(self):
        self.write("README.md", "# Public\n")
        names = ("id_rsa", "id_dsa", "docs/ID_ED25519", "docs/id_ecdsa_sk",
                 "id_mldsa44_ed25519", "ssh_host_rsa_key", "notes.ppk")
        for name in names:
            self.write(name, "SYNTHETIC-CANARY")
        marker = "-----BEGIN " + "OPENSSH " + "PRIVATE KEY-----"
        disguised = "docs/renamed.md"
        self.write(disguised, marker + "\r\nSYNTHETIC-PRIVATE-KEY-CANARY\n")
        before = snapshot(self.project)
        packet = self.export(*(arg for name in (*names, disguised) for arg in ("--source", name)))
        self.assertEqual([item["path"] for item in packet["index"]["sources"]], ["README.md"])
        self.assertIn("private_key_source", self.codes(packet))
        self.assertNotIn("SYNTHETIC-PRIVATE-KEY-CANARY", json.dumps(packet))
        source_id = hashlib.sha256(disguised.encode()).hexdigest()
        self.assertIn("source_not_eligible", self.codes(self.retrieve("--source-id", source_id, "--excerpt", code=1)))
        self.assertEqual(snapshot(self.project), before)

    def test_git_plumbing_preserves_metadata_and_never_invokes_helpers(self):
        self.git("init", "-q")
        self.write("README.md", "# Root\n")
        self.write("payload/private.txt", "UNRELATED")
        self.git("add", ".")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture")
        fsmonitor = self.base / "fsmonitor"
        fsmonitor.write_text(f"#!/bin/sh\ntouch '{self.base / 'ran-fsmonitor'}'\n")
        fsmonitor.chmod(0o700)
        self.git("config", "core.fsmonitor", str(fsmonitor))
        self.git("config", "diff.external", f"touch {self.base / 'ran-diff'}")
        self.write("README.md", "# Staged\n")
        # Disable the fixture's canary while staging. The orient command has no such caller flags.
        self.git("-c", "core.fsmonitor=false", "add", "README.md")
        self.write("README.md", "# Working\n")
        saved = snapshot(self.project)
        result = self.export()
        self.assertEqual(saved, snapshot(self.project))
        git = result["observations"]["git"]
        self.assertEqual(git["head"], self.git("rev-parse", "HEAD"))
        self.assertEqual(git["staged"], "changed")
        self.assertEqual(git["admitted_sources"], "changed")
        self.assertEqual(git["whole_worktree"], "unknown")
        self.assertEqual(git["source_differences"][0]["path"], "README.md")
        self.assertFalse(list(self.base.glob("ran-*")))

    def test_budget_caps_and_result_limits(self):
        for index in range(129):
            self.write(f"docs/{index:03d}.md", "# Result\n")
        result = self.export()
        self.assertEqual(len(result["index"]["sources"]), 128)
        self.assertIn("source_count_limit", self.codes(result))
        self.assertEqual(len(self.retrieve("--query", "result")["results"]), 5)
        self.assertEqual(len(self.retrieve("--query", "result", "--limit", 20)["results"]), 20)
        self.retrieve("--limit", 21, code=1)
        for index in range(18):
            self.write(f"docs/{index:03d}.md", b"x" * (256 * 1024))
        result = self.command()
        self.assertEqual(sum(item["bytes"] for item in result["index"]["sources"]), 4 * 1024 * 1024)
        self.assertIn("total_byte_limit", self.codes(result))
        for index in range(4097):
            (self.project / "docs" / f"payload-{index:04d}").touch()
        incomplete = self.command()
        self.assertIn("entry_limit", self.codes(incomplete))
        self.assertFalse(incomplete["index"]["sources"])

    def test_case_alias_and_forged_excluded_source(self):
        self.write("README.md", "# Main\n")
        self.write("private/README.md", "PRIVATE-CANARY")
        result = self.export("--source", "readme.md")
        self.assertIn("unsafe_entry", self.codes(result))
        stable = result["index"]
        source = stable["sources"][0]
        source["path"] = "private/README.md"
        stable["inventory_sha256"] = self.canonical_digest([{
            "path": source["path"], "sha256": source["sha256"]}])
        source["id"] = hashlib.sha256(source["path"].encode()).hexdigest()
        result["observations"]["sources"][source["path"]] = result["observations"]["sources"].pop("README.md")
        result["index_sha256"] = self.canonical_digest(stable)
        self.index.write_text(json.dumps(result))
        self.assertIn("excluded_path", self.codes(self.retrieve("--excerpt", "--source-id", source["id"], code=1)))

    @staticmethod
    def canonical_digest(value):
        text = json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")) + "\n"
        return hashlib.sha256(text.encode()).hexdigest()

    def test_conflicting_structured_bindings_and_prose_are_distinct(self):
        first = self.write("project-orientation.json", '{"version":"1.0"}')
        second = self.write("alternative/project-orientation.json", '{"version":"2.0"}')
        self.write("pyproject.toml", '[project]\nversion="3.0"\n')
        self.write("docs/specs/contract.md", "# Contract\nVersion: 4.0\n")
        binding = self.base / "bindings.json"
        binding.write_text(json.dumps({p.relative_to(self.project).as_posix(): {
            "category": "specification", "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
            for p in (first, second)}))
        result = self.export("--source", "alternative/project-orientation.json", "--bindings", binding)
        self.assertTrue({"conflicting_bound_declaration", "review_candidate_version"} <= self.codes(result))
        candidates = [item for item in result["index"]["diagnostics"] if item["code"] == "review_candidate_version"]
        self.assertEqual(candidates[0]["references"][0]["start_line"], 2)

    def test_accepted_andes_prose_review_requires_exact_evidence(self):
        paths = ("PRODUCT.md", "ARCHITECTURE.md", "docs/evidence/a2-4-security-correction.md",
                 "docs/evidence/a2-5-acceptance.md", "docs/development-workflow.md")
        for name in paths:
            self.write(name, (REPO / name).read_bytes())
        result = self.export()
        findings = [item for item in result["index"]["diagnostics"]
                    if item["code"] == "review_candidate_installer_status"]
        self.assertEqual({item["references"][0]["path"] for item in findings}, set(paths[:2]))
        self.assertTrue(any("unittest" in item["command"] for item in result["index"]["test_commands"]))
        prose_actions = [item for item in result["index"]["proposed_actions"] if "references" in item]
        self.assertEqual(len(prose_actions), len(findings))
        self.write(paths[2], "Different bytes")
        self.assertNotIn("review_candidate_installer_status", self.codes(self.command()))

    def test_static_build_and_deployment_targets_do_not_imply_test_commands(self):
        self.write("Makefile", "clean:\n")
        self.write("package.json", '{"scripts":{"deploy":"synthetic"}}')
        baseline = self.command()
        self.assertIn("missing_test_commands", self.codes(baseline))
        self.assertFalse(baseline["index"]["test_commands"])
        self.write("project-orientation.json", '{"test_targets":["clean"]}')
        bound = self.command()
        self.assertEqual([item["command"] for item in bound["index"]["test_commands"]], ["make clean"])

    def test_omitted_test_metadata_does_not_establish_target_absence(self):
        self.write("project-orientation.json", '{"test_targets":["smoke"]}')
        self.write("Makefile", b"x" * (256 * 1024 + 1))
        value = self.command()
        self.assertIn("source_size_limit", self.codes(value))
        self.assertIn("target_observation_unavailable", self.codes(value))
        self.assertNotIn("missing_test_target", self.codes(value))

    def test_refused_make_metadata_keeps_targets_unobservable(self):
        self.write("project-orientation.json", '{"test_targets":["smoke"]}')
        outside = self.base / "outside-make"
        outside.write_text("smoke:\n")
        makefile = self.project / "Makefile"
        makefile.symlink_to(outside)
        for kind in ("symlink", "directory", "hard link", "unreadable"):
            with self.subTest(kind=kind):
                before = makefile.lstat()
                value = self.command()
                self.assertIn("target_observation_unavailable", self.codes(value))
                self.assertNotIn("missing_test_target", self.codes(value))
                self.assertFalse(value["index"]["test_commands"])
                after = makefile.lstat()
                self.assertEqual((before.st_mode, before.st_ino, before.st_ctime_ns),
                                 (after.st_mode, after.st_ino, after.st_ctime_ns))
            if kind == "symlink":
                makefile.unlink()
                makefile.mkdir()
            elif kind == "directory":
                makefile.rmdir()
                os.link(outside, makefile)
            elif kind == "hard link":
                makefile.unlink()
                if os.geteuid() == 0:
                    break
                makefile.write_text("smoke:\n")
                makefile.chmod(0)
                self.addCleanup(makefile.chmod, 0o600)

    def test_refused_recursive_entry_keeps_targets_unobservable_regardless_of_suffix(self):
        self.write("project-orientation.json", '{"test_targets":["smoke"]}')
        docs = self.project / "docs"
        docs.mkdir()
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "Makefile").write_text("smoke:\n")
        (docs / "reference.md").symlink_to(outside, target_is_directory=True)
        before = snapshot(self.project)
        value = self.command()
        self.assertIn("unsafe_entry", self.codes(value))
        self.assertIn("target_observation_unavailable", self.codes(value))
        self.assertNotIn("missing_test_target", self.codes(value))
        self.assertFalse(value["index"]["test_commands"])
        self.assertEqual(snapshot(self.project), before)

    def test_discovery_entry_limit_does_not_prove_target_absence(self):
        self.write("project-orientation.json", '{"test_targets":["smoke"]}')
        makefile = self.write("docs/Makefile", "smoke:\n")
        for number in range(4096):
            (makefile.parent / f"entry-{number:04d}").touch()
        value = self.command()
        self.assertIn("entry_limit", self.codes(value))
        self.assertIn("target_observation_unavailable", self.codes(value))
        self.assertNotIn("missing_test_target", self.codes(value))
        self.assertFalse(value["index"]["test_commands"])

    def test_invalid_npm_scripts_are_unobservable_and_valid_scripts_remain_available(self):
        self.write("project-orientation.json", json.dumps({
            "test_targets": ["smoke", "blank", "nul", "test", "absent"]}))
        self.write("package.json", json.dumps({
            "scripts": {"smoke": 42, "blank": "  ", "nul": "x\x00y", "test": "runner --check"}}))
        value = self.command()
        index = value["index"]
        self.assertEqual([item["command"] for item in index["test_commands"]], ["npm run test"])
        for code, expected in (("invalid_package_script", {"smoke", "blank", "nul"}),
                               ("target_observation_unavailable", {"smoke", "blank", "nul"}),
                               ("missing_test_target", {"absent"})):
            self.assertEqual({item["target"] for item in index["diagnostics"] if item["code"] == code}, expected)

    def test_malformed_pytest_configuration_cannot_establish_availability_or_absence(self):
        self.write("project-orientation.json", '{"test_targets":["pytest"]}')
        cases = ('tool = "unexpected"', '[tool]\npytest = []',
                 '[tool.pytest]\nini_options = "unexpected"',
                 '[tool.pytest.ini_options]\ntestpaths = [1]')
        for config in cases:
            with self.subTest(config=config):
                self.write("pyproject.toml", config + "\n")
                value = self.command()
                self.assertIn("invalid_static_metadata", self.codes(value))
                self.assertIn("target_observation_unavailable", self.codes(value))
                self.assertNotIn("missing_test_target", self.codes(value))
                self.assertFalse(value["index"]["test_commands"])
        self.write("pyproject.toml", '[tool.pytest.ini_options]\n')
        value = self.command()
        self.assertEqual([item["command"] for item in value["index"]["test_commands"]], ["python -m pytest"])
        self.assertNotIn("missing_test_target", self.codes(value))

    def test_build_config_presence_alone_does_not_establish_target_availability(self):
        cases = (
            ("pytest.ini", "pytest", "no section\n", "[pytest]\n", "python -m pytest"),
            ("tox.ini", "tox", "[unterminated\n", "[tox]\n", "tox"),
            ("Cargo.toml", "cargo", 'package = "malformed"', '[package]\nname = "fixture"\n', "cargo test"),
            ("go.mod", "go", "module example.invalid/project\n", None, None),
            ("CMakeLists.txt", "ctest", "enable_testing()\n", None, None),
        )
        for name, target, initial, valid, command in cases:
            with self.subTest(name=name):
                self.write("project-orientation.json", json.dumps({"test_targets": [target]}))
                path = self.write(name, initial)
                result = self.command()
                code = "invalid_static_metadata" if valid else "unsupported_target_metadata"
                self.assertIn(code, self.codes(result))
                self.assertIn("target_observation_unavailable", self.codes(result))
                self.assertNotIn("missing_test_target", self.codes(result))
                self.assertFalse(result["index"]["test_commands"])
                self.assertIn(name, {item["path"] for item in result["index"]["sources"]})
                if valid:
                    path.write_text(valid)
                    present = self.command()
                    self.assertEqual([item["command"] for item in present["index"]["test_commands"]], [command])
                    self.assertNotIn("target_observation_unavailable", self.codes(present))
            path.unlink()
        self.write("project-orientation.json", '{"test_targets":["pytest"]}')
        self.write("pytest.ini", "")
        result = self.command()
        self.assertEqual([item["command"] for item in result["index"]["test_commands"]], ["python -m pytest"])

    def test_setup_cfg_contributes_only_observed_tool_sections(self):
        self.write("project-orientation.json", '{"test_targets":["pytest","tox"]}')
        config = self.write("setup.cfg", "[tool:pytest]\naddopts = -q\n[tox:tox]\n")
        present = self.command()
        self.assertEqual([item["command"] for item in present["index"]["test_commands"]],
                         ["python -m pytest", "tox"])
        self.assertNotIn("missing_test_target", self.codes(present))
        config.write_text("unparseable\n")
        invalid = self.command()
        self.assertIn("invalid_static_metadata", self.codes(invalid))
        self.assertIn("target_observation_unavailable", self.codes(invalid))
        self.assertNotIn("missing_test_target", self.codes(invalid))
        config.write_text("[metadata]\nname = example\n")
        ordinary = self.command()
        self.assertIn("missing_test_target", self.codes(ordinary))
        self.assertNotIn("target_observation_unavailable", self.codes(ordinary))

    def test_malformed_implementation_versions_have_an_incomplete_observation(self):
        self.write("project-orientation.json", '{"version":"1.0.0"}')
        cases = (("pyproject.toml", 'project = "unexpected"'),
                 ("pyproject.toml", '[project]\nversion = 3'),
                 ("pyproject.toml", '[project]\nversion = " "'),
                 ("package.json", '{"version":3}'))
        for name, contents in cases:
            with self.subTest(name=name, contents=contents):
                source = self.write(name, contents)
                value = self.command()
                self.assertIn("invalid_static_metadata", self.codes(value))
                self.assertNotIn("version_mismatch", self.codes(value))
            source.unlink()
        self.write("pyproject.toml", '[project]\nversion = "2.0.0"')
        self.assertIn("version_mismatch", self.codes(self.command()))

    def test_dynamic_python_version_is_unavailable_for_a_declared_version(self):
        spec = self.write("bench/project-orientation.json", '{"version":"1.0.0"}')
        pyproject = self.write("bench/pyproject.toml", '[tool.other]\ndynamic = ["unrelated"]\n'
                               '[project]\nname = "example"\ndynamic = ["version"]\n'
                               '[tool.pytest.ini_options]\n')
        before = snapshot(self.project)
        value = self.command("index", "--scope", "bench")
        pending = [item for item in value["index"]["diagnostics"]
                   if item["code"] == "version_observation_unavailable"]
        self.assertEqual(len(pending), 1)
        self.assertEqual([(item["path"], item["start_line"], item["end_line"])
                          for item in pending[0]["references"]],
                         [("bench/project-orientation.json", 1, 1), ("bench/pyproject.toml", 1, 6)])
        self.assertNotIn("version_mismatch", self.codes(value))
        self.assertEqual([item["command"] for item in value["index"]["test_commands"]], ["python -m pytest"])
        self.assertEqual(snapshot(self.project), before)

        spec.write_text("{}")
        self.assertNotIn("version_observation_unavailable", self.codes(self.command("index", "--scope", "bench")))
        spec.write_text('{"version":"1.0.0"}')
        for contents, code in (('dynamic = "version"', "invalid_static_metadata"),
                               ('dynamic = ["version"]\nversion = "2.0.0"', "invalid_static_metadata"),
                               ('dynamic = ["readme"]\nversion = "2.0.0"', "version_mismatch")):
            with self.subTest(contents=contents):
                pyproject.write_text('[project]\nname = "example"\n' + contents + '\n')
                codes = self.codes(self.command("index", "--scope", "bench"))
                self.assertIn(code, codes)
                self.assertNotIn("version_observation_unavailable", codes)
                if code == "invalid_static_metadata":
                    self.assertNotIn("version_mismatch", codes)

    def test_default_makefile_names_and_precedence_in_a_component(self):
        self.write("bench/project-orientation.json", '{"test_targets":["smoke","check"]}')
        self.write("bench/makefile", "smoke:\n")
        lower = self.command("index", "--scope", "bench")["index"]
        self.assertEqual([item["command"] for item in lower["test_commands"]], ["make smoke"])
        self.assertEqual({item["target"] for item in lower["diagnostics"]
                          if item["code"] == "missing_test_target"}, {"check"})
        preferred = self.write("bench/GNUmakefile", "check:\n")
        selected = self.command("index", "--scope", "bench")["index"]
        self.assertEqual([item["command"] for item in selected["test_commands"]], ["make check"])
        self.assertEqual({item["target"] for item in selected["diagnostics"]
                          if item["code"] == "missing_test_target"}, {"smoke"})
        preferred.unlink()
        outside = self.base / "outside-make"
        outside.write_text("check:\n")
        preferred.symlink_to(outside)
        before = snapshot(self.project)
        blocked = self.command("index", "--scope", "bench")
        self.assertIn("unsafe_entry", self.codes(blocked))
        self.assertIn("target_observation_unavailable", self.codes(blocked))
        self.assertNotIn("missing_test_target", self.codes(blocked))
        self.assertFalse(blocked["index"]["test_commands"])
        self.assertEqual(snapshot(self.project), before)

    def test_explicit_missing_preferred_makefile_preserves_fallback(self):
        self.write("bench/project-orientation.json", '{"test_targets":["smoke","absent"]}')
        self.write("bench/Makefile", "smoke:\n")
        before = snapshot(self.project)
        for option in ("--source", "--record"):
            with self.subTest(option=option):
                result = self.command("index", "--scope", "bench", option, "bench/GNUmakefile")
                index = result["index"]
                self.assertEqual([item["command"] for item in index["test_commands"]], ["make smoke"])
                self.assertIn(("source_missing", "bench/GNUmakefile"),
                              {(item["code"], item.get("path")) for item in index["diagnostics"]})
                self.assertEqual({item["target"] for item in index["diagnostics"]
                                  if item["code"] == "missing_test_target"}, {"absent"})
                self.assertNotIn("target_observation_unavailable", self.codes(result))
                self.assertEqual(snapshot(self.project), before)

    def test_refused_preferred_makefile_keeps_bound_sibling_scope_unobservable(self):
        self.write("bench/project-orientation.json", '{"test_targets":["check"]}')
        fallback = self.write("docs/makefile", "check:\n")
        (self.project / "docs/GNUmakefile").symlink_to(fallback.name)
        control = self.base / "bindings.json"
        control.write_text(json.dumps({"docs/makefile": {
            "sha256": hashlib.sha256(fallback.read_bytes()).hexdigest(),
            "category": "implementation", "scope": "bench",
        }}))
        value = self.command("index", "--scope", "bench", "--bindings", control)
        self.assertIn("target_observation_unavailable", self.codes(value))
        self.assertNotIn("missing_test_target", self.codes(value))
        self.assertFalse(value["index"]["test_commands"])

    def test_make_phony_only_targets_and_dynamic_prerequisites(self):
        self.write("project-orientation.json", '{"test_targets":["smoke","verify"]}')
        makefile = self.write("Makefile", ".PHONY: smoke verify\nverify:\n")
        value = self.command()
        self.assertEqual([item["command"] for item in value["index"]["test_commands"]],
                         ["make smoke", "make verify"])
        self.assertNotIn("missing_test_target", self.codes(value))
        makefile.write_text(".PHONY: $(CHECKS)\nverify:\n")
        value = self.command()
        self.assertEqual([item["command"] for item in value["index"]["test_commands"]], ["make verify"])
        self.assertIn("target_observation_unavailable", self.codes(value))
        self.assertNotIn("missing_test_target", self.codes(value))

    def test_literal_multi_target_make_rules_preserve_each_target(self):
        self.write("project-orientation.json", json.dumps({
            "test_targets": ["check", "smoke", "verify", "absent"]}))
        self.write("Makefile", "TEST_OPTS := -q\n.PHONY: test check\n"
                   "test check: shared\nsmoke verify &: shared\n")
        value = self.command()["index"]
        self.assertEqual([item["command"] for item in value["test_commands"]],
                         ["make test", "make check", "make smoke", "make verify"])
        self.assertEqual([(item["code"], item["target"]) for item in value["diagnostics"] if "target" in item],
                         [("missing_test_target", "absent")])

    def test_unparsed_make_rules_keep_unresolved_targets_unobservable(self):
        self.write("project-orientation.json", '{"test_targets":["smoke","test"]}')
        self.write("Makefile", "include project-rules.mk\ntask $(EXTRA):\ntest:\n")
        value = self.command()
        self.assertIn("unsupported_target_metadata", self.codes(value))
        self.assertIn("target_observation_unavailable", self.codes(value))
        self.assertNotIn("missing_test_target", self.codes(value))
        self.assertEqual([item["command"] for item in value["index"]["test_commands"]], ["make test"])

    def test_make_expansions_in_assignments_and_prerequisites_preserve_uncertainty(self):
        self.write("project-orientation.json", '{"test_targets":["smoke","test"]}')
        makefile = self.write("Makefile", "")
        statements = ("RULE := $(eval smoke:)", "RULE := $(CREATE_TARGET)",
                      "private RULE += $(CREATE_TARGET)", "test: RULE := $(CREATE_TARGET)",
                      "setup: $(CREATE_TARGET)")
        for statement in statements:
            with self.subTest(statement=statement):
                makefile.write_text(statement + "\ntest:\n")
                value = self.command()["index"]
                self.assertEqual([item["command"] for item in value["test_commands"]], ["make test"])
                targets = [(item["code"], item["target"])
                           for item in value["diagnostics"] if "target" in item]
                self.assertEqual(targets, [("target_observation_unavailable", "smoke")])
                unsupported = next(item for item in value["diagnostics"]
                                   if item["code"] == "unsupported_target_metadata")
                self.assertEqual(unsupported["references"][0]["start_line"], 1)
        makefile.write_text("RULE := literal:value\ntest: ; @echo $(RULE)\n")
        self.assertIn("missing_test_target", self.codes(self.command()))

    def test_make_blocks_and_target_specific_variables_do_not_establish_targets(self):
        self.write("project-orientation.json", '{"test_targets":["check","verify","lint","smoke"]}')
        self.write("Makefile", "define STAGED\ncheck:\nendef\n"
                   "ifeq (left,right)\nverify:\nendif\n"
                   "lint: FLAGS := -q\nsmoke: ; @FLAG=1 true\n")
        value = self.command()["index"]
        self.assertEqual([item["command"] for item in value["test_commands"]], ["make smoke"])
        self.assertEqual({item["target"] for item in value["diagnostics"]
                          if item["code"] == "target_observation_unavailable"}, {"check", "verify", "lint"})
        self.assertNotIn("missing_test_target", self.codes({"index": value}))

    def test_make_directive_like_names_and_custom_recipe_prefix(self):
        self.write("project-orientation.json", '{"test_targets":["define-test","check"]}')
        makefile = self.write("Makefile", "define-test:\ncheck:\n")
        with self.subTest("directive-like name"):
            ordinary = self.command()["index"]
            self.assertEqual([item["command"] for item in ordinary["test_commands"]],
                             ["make define-test", "make check"])
        with self.subTest("custom recipe prefix"):
            makefile.write_text("lint:\n.RECIPEPREFIX := c\nsmoke:\ncheck:\n")
            custom = self.command()
            self.assertEqual([item["command"] for item in custom["index"]["test_commands"]], ["make lint"])
            self.assertIn("target_observation_unavailable", self.codes(custom))
            self.assertNotIn("missing_test_target", self.codes(custom))

    def test_declared_version_uses_same_validation_as_implementation(self):
        self.write("pyproject.toml", '[project]\nversion = "2.0.0"\n')
        for invalid in ("", "  ", "2.0\x00", 2):
            with self.subTest(version=invalid):
                self.write("project-orientation.json", json.dumps({"version": invalid}))
                value = self.command()
                self.assertIn("invalid_static_metadata", self.codes(value))
                self.assertNotIn("version_mismatch", self.codes(value))
        for declared in ({}, {"version": "2.0.0"}, {"version": "1.0.0"}):
            self.write("project-orientation.json", json.dumps(declared))
            value = self.command()
            self.assertNotIn("invalid_static_metadata", self.codes(value))
            self.assertEqual("version_mismatch" in self.codes(value), declared == {"version": "1.0.0"})

    def test_target_presence_and_absence_use_inspected_metadata(self):
        self.write("project-orientation.json", '{"test_targets":["smoke", "absent"]}')
        self.write("Makefile", "smoke:\n")
        result = self.command()["index"]
        self.assertEqual([item["command"] for item in result["test_commands"]], ["make smoke"])
        self.assertEqual([(item["code"], item["target"]) for item in result["diagnostics"] if "target" in item],
                         [("missing_test_target", "absent")])

    def test_missing_context_recommendations_are_scoped_and_evidence_does_not_bind_tasks(self):
        self.write("lab/evidence/note.md", "# An existing evidence note\n")
        self.write("other/README.md", "# A different component\n")
        before = snapshot(self.project)
        args = ("--scope", "lab")
        value = self.export(*args)
        self.assertEqual(value, self.command("index", *args))
        self.assertEqual(snapshot(self.project), before)
        expected = {"missing_readme", "missing_instructions", "missing_specification",
                    "missing_test_commands", "missing_project_id", "missing_task_contract"}
        actions = value["index"]["proposed_actions"]
        self.assertEqual({item["diagnostic_code"] for item in actions}, expected)
        self.assertEqual(len(actions), len(expected))
        self.assertTrue(all(item["status"] == "recommendation" and item["scope"] == "lab" for item in actions))
        self.assertTrue(expected <= self.codes(value))
        self.assertTrue(value["index"]["evidence_references"])

    def test_matching_task_context_distinguishes_missing_authority_and_evidence(self):
        fixtures, _, control, _ = self.lifecycle_fixture({"kind": "snapshot", "snapshot_sha256": "a" * 64})
        self.write("lab/evidence/review.md", "# Unbound evidence note\n")
        options = ("--scope", "lab", "--project-id", PROJECT_ID,
                   "--record", fixtures["contract"].relative_to(self.project))
        result = self.command("index", *options)
        self.assertTrue({"missing_task_authority", "missing_evidence_context"} <= self.codes(result))
        self.assertNotIn("missing_task_contract", self.codes(result))
        result = self.command("index", *options, "--context", control, "--snapshot-sha256", "a" * 64,
                              "--record", fixtures["check"].relative_to(self.project))
        self.assertNotIn("missing_task_authority", self.codes(result))
        self.assertNotIn("missing_evidence_context", self.codes(result))

    def test_retrieval_source_freshness_has_no_renewed_authority(self):
        root_doc = self.write("AGENTS.md", "# Guidance\n")
        _, context, control, options = self.lifecycle_fixture({"kind": "snapshot", "snapshot_sha256": "a" * 64})
        bindings = self.base / "path-do-not-export.json"
        bindings.write_text(json.dumps({"AGENTS.md": {
            "sha256": hashlib.sha256(root_doc.read_bytes()).hexdigest(), "category": "normative"}}))
        expected = {key: hashlib.sha256(path.read_bytes()).hexdigest()
                    for key, path in (("bindings", bindings), ("validation_context", control))}
        value = self.export("--bindings", bindings, "--context", control, "--project-id", PROJECT_ID,
                            "--snapshot-sha256", "a" * 64, *options)
        bindings.write_text("{}")
        context["inputs"]["fixture"] = "b" * 64
        control.write_text(json.dumps(context))
        result = self.retrieve("--category", "normative")
        self.assertEqual(result["status"], "current")
        self.assertEqual(result["results"][0]["authority"]["status"], "trusted")
        self.assertEqual(result["external_controls"], "not_revalidated")
        self.assertEqual(result["execution_authority"], "not_assessed")
        self.assertEqual(value["observations"]["control_sha256"], expected)
        self.assertNotIn("path-do-not-export.json", self.index.read_text())
        # A prior v1 observation envelope can be retrieved with the same authority boundary.
        del value["observations"]["control_sha256"]
        self.index.write_text(json.dumps(value))
        older = self.retrieve("--category", "normative")
        self.assertEqual(older["execution_authority"], "not_assessed")

    def test_command_cap_preserves_presence_of_late_declared_targets(self):
        self.write("project-orientation.json", '{"test_targets":["final-check","final-package-check"]}')
        self.write("Makefile", "".join(f"test-{index}:\n" for index in range(128)) + "final-check:\n")
        self.write("package.json", json.dumps({"scripts": {
            **{f"test-{index}": "synthetic" for index in range(128)}, "final-package-check": "synthetic"}}))
        value = self.command()
        self.assertEqual(len(value["index"]["test_commands"]), 128)
        self.assertNotIn("missing_test_target", self.codes(value))

    def test_entrypoint_freshness_follows_type_observation(self):
        self.write("README.md", "# Main\n")
        self.write("project-orientation.json", '{"entrypoints":{"run":"run.py"}}')
        target = self.write("run.py", "pass\n")
        first = self.export()
        source = next(item for item in first["index"]["sources"] if item["path"] == "README.md")
        self.assertEqual(self.retrieve("--excerpt", "--source-id", source["id"])["status"], "current")
        os.link(target, self.base / "unapproved-link")
        result = self.retrieve("--excerpt", "--source-id", source["id"], code=1)
        self.assertIn("target_changed", self.codes(result))
        self.assertFalse(result["results"])
        self.assertIn("target_observation_unavailable", self.codes(self.command()))

    def test_accepted_decisions_need_disposition_and_report_ambiguity(self):
        bindings = {}
        for index in range(3):
            locator = f"docs/Decisions/choice-{index}.md"
            path = self.write(locator, f"# Choice {index}\n")
            bindings[locator] = {"category": "normative", "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
            if index < 2:
                bindings[locator]["decision"] = "accepted"
        control = self.base / "bindings.json"
        control.write_text(json.dumps(bindings))
        value = self.export("--bindings", control)
        refusal = next(item for item in value["index"]["diagnostics"] if item["code"] == "decision_disposition_missing")
        self.assertEqual(refusal["path"], "docs/Decisions/choice-2.md")
        ambiguity = next(item for item in value["index"]["diagnostics"] if item["code"] == "ambiguous_precedence")
        self.assertEqual(len(ambiguity["references"]), 2)

    def lifecycle_fixture(self, current_source):
        fixtures = {}
        for name in ("contract", "attempt", "check", "assessment", "handoff"):
            fixtures[name] = self.write(f"lab/records/l1-{name}.json",
                                        (RECORDS / f"l1-{name}.json").read_bytes())
        context = json.loads((RECORDS / "l1-caller-context.json").read_bytes())
        context["source"] = current_source
        for name in ("attempt", "check", "handoff"):
            record = json.loads(fixtures[name].read_bytes())
            record["source"] = current_source
            if name == "check":
                record["attempt_sha256"] = context["checks"]["smoke"]["attempt_sha256"]
            raw = json.dumps(record).encode()
            fixtures[name].write_bytes(raw)
            if name == "attempt":
                context["checks"]["smoke"]["attempt_sha256"] = hashlib.sha256(raw).hexdigest()
            if name == "check":
                context["checks"]["smoke"]["receipt_sha256"] = hashlib.sha256(raw).hexdigest()
            if name == "handoff":
                context["handoff_approval"]["handoff_sha256"] = hashlib.sha256(raw).hexdigest()
        control = self.base / "context.json"
        control.write_text(json.dumps(context))
        options = [option for path in fixtures.values()
                   for option in ("--record", path.relative_to(self.project))]
        return fixtures, context, control, options

    def test_git_record_intake_accepts_a_newer_clean_source(self):
        self.git("init", "-q")
        self.write("README.md", "# Lab\n")
        self.git("add", "README.md")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture")
        _, _, control, options = self.lifecycle_fixture({
            "kind": "git", "commit": self.git("rev-parse", "HEAD"), "dirty_state": "clean"})
        opts = ("--project-id", PROJECT_ID, "--context", control, *options)
        indexed = self.command("index", *opts)
        self.assertEqual(indexed["index"]["lifecycle"]["source_binding"], "matched")
        self.assertEqual(indexed["index"]["lifecycle"]["evidence_freshness"], "current")
        self.assertEqual(indexed["observations"]["git"]["admitted_sources"], "changed")
        self.write("README.md", "# Changed source\n")
        refused = self.command("index", *opts)
        self.assertEqual(refused["index"]["lifecycle"]["source_binding"], "mismatch")

    def test_standalone_records_match_independent_context(self):
        current_source = {"kind": "snapshot", "snapshot_sha256": "a" * 64}
        fixtures, context, control, options = self.lifecycle_fixture(current_source)
        opts = ("--project-id", PROJECT_ID, "--snapshot-sha256", "a" * 64, *options)
        untrusted = self.command("index", *opts)
        self.assertEqual(untrusted["index"]["lifecycle"]["contract_binding"], "unbound")
        trusted = self.command("index", "--context", control, *opts)
        lifecycle = trusted["index"]["lifecycle"]
        self.assertEqual(lifecycle["contract_binding"], "bound")
        self.assertEqual(lifecycle["source_binding"], "matched")
        self.assertEqual(lifecycle["evidence_freshness"], "current")
        self.assertEqual(lifecycle["actions"][0]["status"], "recommendation")
        self.assertNotEqual(trusted["index_sha256"], current_source["snapshot_sha256"])
        stale_handoff = json.loads(fixtures["handoff"].read_bytes())
        stale_handoff["source"]["snapshot_sha256"] = "c" * 64
        fixtures["handoff"].write_text(json.dumps(stale_handoff))
        historic = json.loads(fixtures["check"].read_bytes())
        historic.update(outcome="failed", source={"kind": "snapshot", "snapshot_sha256": "c" * 64})
        self.write("lab/records/historic.json", json.dumps(historic))
        scanned = self.command("index", "--context", control, *opts,
                               "--record", "lab/records/historic.json")
        found = scanned["index"]["lifecycle"]
        self.assertEqual(found["evidence_freshness"], "current")
        self.assertEqual(found["handoff_freshness"], "stale")
        self.assertTrue(any(item.get("outcome") == "failed" and item["status"] == "historical"
                            for item in found["records"]))
        unidentified = self.command("index", "--context", control, "--project-id", PROJECT_ID, *options)
        self.assertEqual(unidentified["index"]["lifecycle"]["source_binding"], "unknown")
        self.assertNotEqual(unidentified["index"]["lifecycle"]["evidence_freshness"], "current")
        context["inputs"]["fixture"] = "b" * 64
        control.write_text(json.dumps(context))
        mismatch = self.command("index", "--context", control, *opts)
        self.assertIn("frozen_input_mismatch", self.codes(mismatch))
        self.assertEqual(mismatch["index"]["lifecycle"]["contract_binding"], "bound")
        self.assertNotEqual(mismatch["index"]["lifecycle"]["evidence_freshness"], "current")


    def test_historical_native_receipt_cannot_be_relabelled_as_foreign(self):
        source = {"kind": "snapshot", "snapshot_sha256": "a" * 64}
        fixtures, context, control, options = self.lifecycle_fixture(source)

        def put(path, record):
            raw = json.dumps(record).encode()
            path.write_bytes(raw)
            return hashlib.sha256(raw).hexdigest()

        receipt = json.loads(fixtures["check"].read_bytes())
        historic = {**receipt, "source": {"kind": "snapshot", "snapshot_sha256": "b" * 64}}
        historical_path = self.project / "lab/records/historic.json"
        historical_digest = put(historical_path, historic)
        foreign = {
            "kind": "evidence_reference", "schema_version": "1.0.0", "access": "public",
            "project_id": "1c374883-91a8-4e86-9b41-5d2e96782b81",
            "evidence_sha256": historical_digest, "availability": "available",
            "issuer_schema": {"id": "andes.evidence_receipt", "version": "1.0.0"},
            "provenance": [],
        }
        receipt_digest = put(fixtures["check"], {**receipt, "references": [foreign]})
        context["external_evidence"] = [foreign]
        context["checks"]["smoke"]["receipt_sha256"] = receipt_digest
        control.write_text(json.dumps(context))
        value = self.command("index", "--context", control, "--project-id", PROJECT_ID,
                             "--snapshot-sha256", "a" * 64, *options, "--record", "lab/records/historic.json")
        result = value["index"]["lifecycle"]
        self.assertEqual(result["contract_binding"], "bound")
        self.assertEqual(result["evidence_freshness"], "blocked")
        self.assertIn("invalid_external_evidence", self.codes(result["validation"]))
        self.assertFalse(result["validation"]["resume_ready"])


if __name__ == "__main__":
    unittest.main()
