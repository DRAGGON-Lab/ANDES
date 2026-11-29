import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CATALOG = "catalog/core.json"
REFERENCE = "skills/andes-orient/references/revision-mismatch.md"


class ReleaseCandidateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.commit = self.run_git("rev-parse", "HEAD").decode().strip()
        self.artifact, self.report = self.build("core")

    def run_git(self, *args):
        return subprocess.check_output(["git", *args], cwd=ROOT)

    def run_script(self, script, *args):
        return subprocess.run([sys.executable, "-B", str(ROOT / "scripts" / script), *map(str, args)],
                              cwd=ROOT, capture_output=True, timeout=15)

    def build(self, name):
        artifact = self.root / name
        pin = self.root / (name + ".sha256")
        result = self.run_script("package_core.py", "--source-commit", self.commit,
                                 "--output-dir", artifact, "--pin-file", pin)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(pin.read_text(), report["manifest_sha256"] + "\n")
        return artifact, report

    def resolve(self, directory, *, pin=None, runtime="0.172.0", platform="darwin", extra=()):
        return self.run_script("resolve_release.py", directory, "--release", "andes@0.1.0", "--manifest-sha256",
                               pin or self.report["manifest_sha256"], "--runtime-version", runtime,
                               "--platform", platform, "--architecture", "arm64",
                               "--adapter", "codex-project-local@1.0.0", *extra)

    def test_real_candidate_is_reproducible_and_matches_git(self):
        second, report = self.build("core-again")
        self.assertEqual(self.report, report)
        for item in report["inventory"]:
            path = item["path"]
            raw = (self.artifact / path).read_bytes()
            self.assertEqual(raw, (second / path).read_bytes())
            if path not in {"manifest.json", "adapter.json", "provenance.json"}:
                self.assertEqual(raw, self.run_git("show", self.commit + ":" + path))
        result = self.resolve(self.artifact)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(self.resolve(self.artifact).stdout, result.stdout)
        self.assertEqual(data["source"]["commit"], self.commit)
        self.assertEqual([x["identity"] for x in data["components"]],
                         [f"andes.{name}@0.1.0" for name in ("contract", "handoff", "norms", "orient", "routing", "verify")])
        self.assertEqual([x["path"] for x in data["resources"]], ["LICENSE", REFERENCE])
        self.assertEqual((data["adapter"]["platform"], data["adapter"]["architecture"],
                          data["adapter"]["runtime"]["version"]), ("darwin", "arm64", "0.172.0"))

    def test_resolver_refuses_modified_or_unsupported_candidate(self):
        changed = self.root / "changed"
        missing = self.root / "missing"
        extra = self.root / "extra"
        for path in (changed, missing, extra):
            shutil.copytree(self.artifact, path)
        with (changed / "skills/andes-verify/SKILL.md").open("ab") as stream:
            stream.write(b"\nChanged body.\n")
        (missing / REFERENCE).unlink()
        (extra / "undeclared.md").touch()
        for label, result, diagnostic in (
            ("pin", self.resolve(self.artifact, pin="0" * 64), b"SHA-256 mismatch"),
            ("skill", self.resolve(changed), b"skills/andes-verify/SKILL.md: SHA-256 mismatch"),
            ("reference", self.resolve(missing), b"missing entry"),
            ("profile", self.resolve(self.artifact, extra=("--profile", "andes.unlisted@0.1.0")), b"unknown"),
            ("runtime", self.resolve(self.artifact, runtime="0.0.0"), b"runtime-version"),
            ("platform", self.resolve(self.artifact, platform="linux"), b"platform"),
            ("extra", self.resolve(extra), b"undeclared entry"),
        ):
            with self.subTest(case=label):
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stdout, b"")
                self.assertIn(diagnostic, result.stderr)

    def test_packager_requires_exact_ref_and_external_pin(self):
        for commit, output, pin in (
            ("HEAD", self.root / "ref", self.root / "ref.sha256"),
            (self.commit, self.root / "inner", self.root / "inner/manifest.sha256"),
            (self.commit, self.artifact, self.root / "fresh.sha256"),
        ):
            result = self.run_script("package_core.py", "--source-commit", commit,
                                     "--output-dir", output, "--pin-file", pin)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertFalse(pin.exists())
