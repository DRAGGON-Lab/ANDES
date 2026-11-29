"""Build the local ANDES core candidate from an exact Git commit."""
import sys

sys.dont_write_bytecode = True

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
from types import SimpleNamespace

import resolve_release

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "https://github.com/DRAGGON-Lab/ANDES"
RELEASE = "andes@0.1.0"
FOUR = ("andes-contract", "andes-handoff", "andes-orient", "andes-verify")
CATALOG = "catalog/core.json"
REFERENCE = "skills/andes-orient/references/revision-mismatch.md"
COMPONENTS = {
    "andes.norms@0.1.0": "CONSTITUTION.md",
    "andes.routing@0.1.0": "skills/ROUTING.md",
    **{f"andes.{name.removeprefix('andes-')}@0.1.0": f"skills/{name}/SKILL.md" for name in FOUR},
}
PAYLOADS = (*COMPONENTS.values(), REFERENCE, "LICENSE")
ADAPTER = "adapter.json"
PROVENANCE = "provenance.json"


def encoded(data):
    return (json.dumps(data, sort_keys=True, ensure_ascii=True, separators=(",", ":")) + "\n").encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def git(*args):
    return subprocess.run(
        ["git", "--no-replace-objects", "-C", str(ROOT), *args],
        check=True, capture_output=True, timeout=15,
    ).stdout


def tracked_blobs(commit, paths, *, trees=()):
    if not re.fullmatch(r"[0-9a-f]{40}", commit) or git("rev-parse", "--verify", commit + "^{commit}").decode().strip() != commit:
        raise ValueError("Supply the full SHA of an existing source commit.")
    listing = git("ls-tree", "-rz", commit, "--", *paths, *trees)
    blobs = {}
    for entry in listing.split(b"\0")[:-1]:
        metadata, name = entry.decode().split("\t", 1)
        mode, kind, blob = metadata.split()
        if kind != "blob" or mode not in {"100644", "100755"} or name not in paths:
            raise ValueError(f"Unexpected source entry in core allowlist: {name}")
        blobs[name] = git("cat-file", "blob", blob)
    if set(blobs) != set(paths):
        raise ValueError("The source commit is missing a required core file.")
    return blobs


def source_files(commit):
    blobs = tracked_blobs(commit, (CATALOG, *PAYLOADS), trees=tuple(f"skills/{name}" for name in FOUR))
    catalog = resolve_release.parse_json(blobs[CATALOG], CATALOG)
    components = {resolve_release.validate_catalog.identity(item): item["path"] for item in catalog["components"]}
    if components != COMPONENTS or set(catalog["core"]) != COMPONENTS.keys() or catalog["profiles"]:
        raise ValueError("This candidate requires the exact six core components and an empty profile catalog.")
    return blobs


def resolve(artifact, release, pin):
    adapter = resolve_release.SUPPORTED_ADAPTER
    return resolve_release.resolve_with_catalog(SimpleNamespace(
        artifact=artifact, release=release, manifest_sha256=pin, profile=[],
        adapter=resolve_release.validate_catalog.identity(adapter),
        runtime_version=adapter["runtime"]["version"], platform=adapter["platform"],
        architecture=adapter["architecture"],
    ))


def write_artifact(output, pin_file, source_commit, blobs, *, release=RELEASE, test_fixture=None):
    output, pin_file = (path.parent.resolve(strict=True) / path.name for path in (output, pin_file))
    if pin_file.is_relative_to(output) or output.is_relative_to(pin_file) or pin_file.exists() or pin_file.is_symlink():
        raise ValueError("Use a fresh external pin path outside the artifact.")
    repository = {"repository": REPOSITORY, "commit": source_commit}
    catalog = resolve_release.parse_json(blobs[CATALOG], CATALOG)
    provenance = {
        "source": repository, "license": "LICENSE",
        "components": {resolve_release.validate_catalog.identity(item): item["provenance"]
                       for item in catalog["components"]},
    }
    if test_fixture is not None:
        provenance["test_only"] = test_fixture
    blobs = {**blobs, ADAPTER: encoded(resolve_release.SUPPORTED_ADAPTER), PROVENANCE: encoded(provenance)}
    records = {path: {"path": path, "sha256": sha(raw)} for path, raw in sorted(blobs.items())}
    name, version = release.split("@")
    manifest = {
        "schema_version": "1.0.0", "release": {"id": name, "version": version}, "source": repository,
        "catalog": {**records[CATALOG], "schema_version": catalog["schema_version"]},
        "adapter": records[ADAPTER], "provenance": records[PROVENANCE], "profiles": [],
        "files": [records[path] for path in sorted(PAYLOADS)],
    }
    raw = encoded(manifest)
    pin = sha(raw)
    output.mkdir()
    try:
        for path, contents in sorted({**blobs, resolve_release.MANIFEST: raw}.items()):
            file = output / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(contents)
        resolve(output, release, pin)
        with pin_file.open("x", encoding="ascii") as stream:
            stream.write(pin + "\n")
    except BaseException:
        shutil.rmtree(output)
        raise
    inventory = sorted([*records.values(), {"path": resolve_release.MANIFEST, "sha256": pin}],
                       key=lambda item: item["path"])
    return {"release": release, "source": repository, "manifest_sha256": pin,
            "artifact_sha256": sha(encoded(inventory)), "inventory": inventory}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--pin-file", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = write_artifact(args.output_dir, args.pin_file, args.source_commit, source_files(args.source_commit))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"core packaging failed: {error}", file=sys.stderr)
        return 1
    print(encoded(result).decode(), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
