"""Source classification and static comparisons for A3.2."""
from collections import defaultdict
import configparser
from pathlib import PurePosixPath
import re
import tomllib

from orientation_paths import Refusal, fold, relative
from resolve_release import parse_json

INSTRUCTIONS = {"AGENTS.md", "AGENT.md", "CONSTITUTION.md", "CLAUDE.md", "GEMINI.md", "CODEOWNERS"}
MAKEFILES = ("GNUmakefile", "makefile", "Makefile")
TARGET_METADATA = {*MAKEFILES, "pyproject.toml", "package.json", "pytest.ini", "tox.ini",
                   "setup.cfg", "Cargo.toml", "go.mod", "CMakeLists.txt"}
METADATA = TARGET_METADATA | {"uv.lock", "project-orientation.json"}
PARSED_BUILD_COMMANDS = {
    "pytest.ini": ("python -m pytest", "pytest"),
    "tox.ini": ("tox", "tox"),
    "Cargo.toml": ("cargo test", "cargo"),
}
UNSUPPORTED_BUILD_TARGETS = {"go.mod": "go", "CMakeLists.txt": "ctest"}
DOC_DIRS = {"doc", "docs", "documentation", "adr", "adrs", "decisions", "spec", "specs",
            "requirements", "design", "designs", "evidence"}
TEXT_DOCS = {".md", ".rst", ".adoc", ".txt", ".markdown"}
CATEGORIES = {"normative", "specification", "implementation", "coordination", "evidence", "informational"}
ADR = re.compile(r"(?:adr[-_.]?\d+.*|decision[-_.].+)\.(?:md|rst|adoc|txt)", re.I)
TITLE = re.compile(r"^ {0,3}#{1,6}[ \t]+(.+)$")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
MAKE_TARGET = re.compile(r"^([A-Za-z0-9_.-]+(?:[ \t]+[A-Za-z0-9_.-]+)*)[ \t]*&?::?(?![:=])")
MAKE_ASSIGNMENT = re.compile(r"^(?:(?:override|private|export)[ \t]+)*[A-Za-z0-9_.-]+[ \t]*(?::{1,3}|[+?!])?=")
MAKE_DEFINE = re.compile(r"^(?:(?:override|private|export)[ \t]+)*define(?:[ \t]|$)")
MAKE_CONDITIONAL = re.compile(r"^(?:ifeq|ifneq|ifdef|ifndef)(?:[ \t]|$)")
MAKE_RECIPE_PREFIX = re.compile(r"^(?:(?:override|private|export)[ \t]+)*\.RECIPEPREFIX[ \t]*(?::{1,3}|[+?!])?=")
MAKE_DYNAMIC = re.compile(r"^(?:-?include|sinclude|else|endif|endef)(?:[ \t]|$)|[:$]")
TARGET_NAME = re.compile(r"[a-zA-Z][a-zA-Z0-9:._-]{0,79}")
DOC_COMMAND = re.compile(
    r"(?:\.venv/bin/)?python(?:3)? (?:-B )?-m (?:unittest|pytest)(?: |$)|"
    r"uv run (?:pytest|python -m unittest)(?: |$)|"
    r"(?:make (?:test|check)|npm test|cargo test|go test|ctest)(?: |$)")
TEST_TARGET = re.compile(r"(?:^|[:._-])(?:tests?|check|verify|smoke|lint|pytest|unittest|ci)(?:$|[:._-])", re.I)
PROSE_VERSION = re.compile(r"^Version: ([A-Za-z0-9.\-+]{1,80})\s*$", re.I)
MAX_SECTIONS = 128
MAX_FACTS = 128

# A source-bound review case. Exact accepted evidence pins keep this from being applied
# to projects that happen to use the same filenames or self-identify as ANDES.
ANDES_EVIDENCE = (
    ("docs/evidence/a2-4-security-correction.md",
     "41d2aeec1d6c7511ac8a89a16e951ff39fa6dc23c3b087480722383e82622f02", 27, 43),
    ("docs/evidence/a2-5-acceptance.md",
     "0ec3786d8a1b0d4725c206e180a9d9ead5c0d43c61b6d18b718918b01c52d164", 3, 13),
)
ANDES_REVIEW = (
    ("PRODUCT.md", 3, "ANDES is not an installable or released product."),
    ("PRODUCT.md", 29, "or release-installation/rollback verification."),
    ("PRODUCT.md", 61, "A2.5 and A4.5 are planned frontiers"),
    ("ARCHITECTURE.md", 3, "it has no production installer or released runtime."),
    ("ARCHITECTURE.md", 83, "Production installation and ownership-aware rollback remain unimplemented requirements."),
)
ANDES_WORDING = (
    "The project-local managed installer and offline rollback were verified under A2.4. "
    "A2.5 accepted the exact local ANDES core 0.1.0 candidate for macOS ARM64 with Codex CLI 0.172.0. "
    "Distribution, tagging and artifact publication require separate authorization."
)


def within(scope, ancestor):
    return ancestor == "." or scope == ancestor or scope.startswith(ancestor + "/")


def is_instruction(name):
    return name in INSTRUCTIONS or name == "AGENTS.override.md"


def conventional(name):
    file = PurePosixPath(name)
    return (is_instruction(name) or name in METADATA or file.suffix.lower() in TEXT_DOCS)


def component_file(name):
    return is_instruction(name) or name in METADATA or name.upper().startswith("README")


def inferred_category(path):
    file = PurePosixPath(path)
    labels = {part.lower() for part in file.parts[:-1]}
    if is_instruction(file.name) or decision_path(path):
        return "normative", "conventional_authority_path"
    if file.name in {"PRODUCT.md", "ARCHITECTURE.md", "project-orientation.json"} or labels & {
            "spec", "specs", "requirements", "design", "designs"}:
        return "specification", "conventional_specification_path"
    if file.name in METADATA:
        return "implementation", "static_metadata_filename"
    if labels & {"tasks", "planning"} or file.stem.lower() in {"backlog", "todo", "roadmap"}:
        return "coordination", "conventional_coordination_path"
    if labels & {"evidence", "receipts"}:
        return "evidence", "conventional_evidence_path"
    return "informational", "documentation_path"


def decision_path(path):
    file = PurePosixPath(path)
    return bool(ADR.fullmatch(file.name) or {fold(part) for part in file.parts[:-1]} & {"adr", "adrs", "decisions"})


def classify(path, sha, binding, record_kind, report):
    category, basis = inferred_category(path)
    if record_kind:
        category = ("coordination" if record_kind in {"task_contract", "handoff"}
                    else "evidence")
        basis = "a3_1_record_kind"
    status = "unbound"
    decision = "unverified" if decision_path(path) else None
    if binding:
        if binding["sha256"] != sha:
            report("trust_digest_mismatch", path=path)
        elif decision is not None and binding.get("decision") not in {"accepted", "superseded"}:
            report("decision_disposition_missing", path=path)
        else:
            category = binding["category"]
            basis = "caller_digest_binding"
            decision = binding.get("decision")
            status = "trusted" if decision != "superseded" else "superseded"
    result = {"basis": basis, "status": status}
    if decision is not None:
        result["decision"] = decision
    return category, result


def sections(text, path, report):
    lines = text.split("\n") if text else [""]
    if len(lines) > 1 and not lines[-1]:
        lines.pop()
    marks = [(1, None)]
    if PurePosixPath(path).suffix.lower() in {".md", ".markdown"}:
        fence = None
        for number, line in enumerate(lines, 1):
            marker = FENCE.match(line)
            if marker:
                delimiter, rest = marker.groups()
                if fence is None:
                    fence = delimiter
                elif delimiter.startswith(fence) and not rest.strip():
                    fence = None
                continue
            title = TITLE.match(line) if fence is None else None
            heading = title[1].strip().rstrip("#").rstrip()[:160] if title else ""
            if heading:
                if len(marks) == MAX_SECTIONS and number != 1:
                    report("section_limit", path=path)
                    break
                if number == 1:
                    marks.clear()
                marks.append((number, heading))
    ends = [item[0] - 1 for item in marks[1:]] + [len(lines)]
    return [{"start_line": start, "end_line": end, **({"heading": heading} if heading else {})}
            for (start, heading), end in zip(marks, ends)]


def reference(source, start=None, end=None):
    return {"source_id": source["id"], "path": source["path"], "start_line": start or 1,
            "end_line": end or start or source["sections"][-1]["end_line"]}


def declaration_line(text, key):
    pattern = re.compile(r"^\s*(?:\"" + re.escape(key) + r"\"\s*:|" + re.escape(key) + r"\s*=)")
    return next((number for number, line in enumerate(text.split("\n"), 1) if pattern.match(line)), None)


def safe_target(project, scope, path):
    if not isinstance(path, str):
        return None
    relative(path)
    full = path if scope == "." else f"{scope}/{path}"
    return project.target(full)


def version_value(metadata):
    if "version" not in metadata:
        return None
    value = metadata["version"]
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError("expected a version string")
    return value


def optional_table(table, name):
    if name not in table:
        return None
    value = table[name]
    if not isinstance(value, dict):
        raise ValueError("expected a configuration table")
    return value


def parse_ini(text):
    config = configparser.ConfigParser(interpolation=None)
    config.read_string(text)
    return config


def validate_build_metadata(name, text):
    if name == "Cargo.toml":
        manifest = tomllib.loads(text)
        package = optional_table(manifest, "package")
        workspace = optional_table(manifest, "workspace")
        if package is not None:
            label = package.get("name")
            if not isinstance(label, str) or not label.strip():
                raise ValueError("Cargo package name is missing or invalid")
        else:
            members = workspace.get("members") if workspace is not None else None
            if not isinstance(members, list) or not members or any(
                not isinstance(item, str) or not item.strip() for item in members
            ):
                raise ValueError("Cargo workspace has no supported member list")
        return

    config = parse_ini(text)
    if name == "pytest.ini":
        if config.has_section("pytest") or not config.sections() and not config.defaults():
            return
    elif any(section in {"tox", "testenv"} or section.startswith("testenv:") for section in config.sections()):
        return
    raise ValueError("unsupported or missing INI configuration section")


def spec_facts(text):
    values = parse_json(text.encode(), "orientation specification")
    if (not isinstance(values, dict) or values.keys() - {"version", "entrypoints", "test_targets"}
            or ("entrypoints" in values and not isinstance(values["entrypoints"], dict))
            or ("test_targets" in values and not isinstance(values["test_targets"], list))):
        raise ValueError("invalid orientation specification")
    version_value(values)
    targets = values.get("test_targets", [])
    entries = values.get("entrypoints", {})
    if (len(targets) > MAX_FACTS or len(entries) > MAX_FACTS
            or not all(isinstance(value, str) and TARGET_NAME.fullmatch(value) for value in targets)
            or not all(TARGET_NAME.fullmatch(key) and isinstance(value, str) and 0 < len(value) <= 1024
                       for key, value in entries.items())):
        raise ValueError("invalid bounded declaration")
    return values


def documented_commands(text):
    """Recognize a small set of test invocations in shell code fences."""
    fence = None
    for number, line in enumerate(text.split("\n"), 1):
        marker = FENCE.match(line)
        if marker:
            delimiter, info = marker.groups()
            if fence is None:
                fence = (delimiter, info.strip().lower() in {"sh", "shell", "bash", "zsh"})
            elif delimiter.startswith(fence[0]) and not info.strip():
                fence = None
            continue
        body = line.strip().removeprefix("$ ")
        if (fence and fence[1] and len(body) <= 256 and DOC_COMMAND.match(body)
                and not any(char in body for char in "`;|&<>") and "\\" not in body):
            yield number, body


def make_rules(text):
    """Yield literal rules and mark bodies that require Make interpretation."""
    blocks = []
    continued = False
    for line, body in enumerate(text.split("\n"), 1):
        if body.startswith("\t"):
            continue
        statement = body.partition("#")[0].strip()
        if MAKE_RECIPE_PREFIX.match(statement):
            yield line, None
            break
        was_continued, continued = continued, statement.endswith("\\")
        if was_continued or continued:
            yield line, None
            continue
        if MAKE_DEFINE.match(statement):
            blocks.append("endef")
            yield line, None
        elif MAKE_CONDITIONAL.match(statement) and (not blocks or blocks[-1] != "endef"):
            blocks.append("endif")
            yield line, None
        elif blocks:
            if statement == blocks[-1]:
                blocks.pop()
        elif MAKE_ASSIGNMENT.match(statement):
            if "$" in statement:
                yield line, None
        else:
            rule = MAKE_TARGET.match(statement)
            if rule:
                suffix = statement[rule.end():].lstrip()
                if MAKE_ASSIGNMENT.match(suffix):
                    if "$" in suffix:
                        yield line, None
                    continue
                prerequisites = suffix.partition(";")[0]
                targets = rule[1].split()
                if ".PHONY" in targets:
                    names = prerequisites.split()
                    if all(TARGET_NAME.fullmatch(name) for name in names):
                        targets.extend(names)
                    else:
                        yield line, None
                elif "$" in prerequisites:
                    yield line, None
                yield line, targets
            elif MAKE_DYNAMIC.search(statement):
                yield line, None


def selected_makefiles(locations):
    selected = {}
    for path in locations:
        candidate = PurePosixPath(path)
        if candidate.name not in MAKEFILES:
            continue
        current = selected.get(candidate.parent)
        if current is None or MAKEFILES.index(candidate.name) < MAKEFILES.index(current.name):
            selected[candidate.parent] = candidate
    return {path.as_posix() for path in selected.values()}


def static_context(project, sources, texts, locations, incomplete, refused_makefiles, report):
    commands = []
    implementations = defaultdict(list)
    dynamic_versions = defaultdict(list)
    specifications = defaultdict(list)
    available_declared_tests = set()
    candidates = locations | refused_makefiles
    makefiles = selected_makefiles(candidates)
    unavailable_scopes = incomplete | {scope for path, scope in candidates.items()
                                       if path not in texts and PurePosixPath(path).name in TARGET_METADATA
                                       and (PurePosixPath(path).name not in MAKEFILES or path in makefiles)}
    unavailable_make_dirs = {PurePosixPath(path).parent for path in makefiles if path not in texts}
    unavailable_scopes.update(source["scope"] for source in sources
                              if PurePosixPath(source["path"]).name in MAKEFILES
                              and PurePosixPath(source["path"]).parent in unavailable_make_dirs)
    unobservable_tests = set()
    omitted_commands = False

    for source in sources:
        path = source["path"]
        if PurePosixPath(path).name == "project-orientation.json":
            try:
                specifications[source["scope"]].append((spec_facts(texts[path]), source))
            except ValueError:
                report("invalid_static_metadata", path=path)
    declared_tests = {(scope, target) for scope, group in specifications.items()
                      for spec, _ in group for target in spec.get("test_targets", [])}

    def command(scope, text, ref, target=None, *, test_command=False):
        nonlocal omitted_commands
        if target:
            key = (scope, target)
            if key in declared_tests:
                available_declared_tests.add(key)
            if not (test_command or TEST_TARGET.search(target) or key in declared_tests):
                return
        if len(commands) < MAX_FACTS:
            commands.append({"scope": scope, "command": text, "reference": ref,
                             **({"target": target} if target else {})})
        elif not omitted_commands:
            report("test_command_limit", references=[ref])
            omitted_commands = True


    def verify_path(scope, locators, expected, ref, code):
        incomplete = False
        for path in locators:
            try:
                if safe_target(project, scope, path) == expected:
                    return
            except FileNotFoundError:
                continue
            except (OSError, Refusal, ValueError):
                incomplete = True
        report("target_observation_unavailable" if incomplete else code, references=[ref])

    for source in sources:
        path, scope = source["path"], source["scope"]
        text = texts[path]
        file = PurePosixPath(path)
        name = file.name
        if name in MAKEFILES:
            if path not in makefiles:
                continue
            first_unparsed = None
            seen_targets = set()
            for line, targets in make_rules(text):
                if targets is None:
                    first_unparsed = first_unparsed or line
                    continue
                for target in targets:
                    if target not in seen_targets and TARGET_NAME.fullmatch(target):
                        seen_targets.add(target)
                        command(scope, "make " + target, reference(source, line), target)
            if first_unparsed is not None:
                unavailable_scopes.add(scope)
                report("unsupported_target_metadata", path=path, references=[reference(source, first_unparsed)])
            continue
        if file.suffix.lower() in {".md", ".markdown"}:
            for line, value in documented_commands(text):
                command(scope, value, reference(source, line))
            continue
        try:
            if name == "package.json":
                data = parse_json(text.encode(), "package metadata")
                if not isinstance(data, dict):
                    raise ValueError("invalid package metadata")
                implementations[scope].append((version_value(data), source))
                if "scripts" in data and not isinstance(data["scripts"], dict):
                    raise ValueError("invalid package scripts")
                scripts = data.get("scripts", {})
                command_names = []
                invalid = 0
                for entry, script in sorted(scripts.items()):
                    key = (scope, entry)
                    eligible_name = TARGET_NAME.fullmatch(entry)
                    if not isinstance(script, str) or not script.strip() or "\0" in script:
                        if key in declared_tests:
                            unobservable_tests.add(key)
                        if invalid < MAX_FACTS:
                            report("invalid_package_script", path=path,
                                   references=[reference(source, declaration_line(text, entry) if eligible_name else 1)],
                                   **({"target": entry} if eligible_name else {}))
                        invalid += 1
                        continue
                    if key in declared_tests:
                        available_declared_tests.add(key)
                    if eligible_name and (TEST_TARGET.search(entry) or key in declared_tests):
                        command_names.append(entry)
                if invalid > MAX_FACTS:
                    report("invalid_package_script_limit", path=path, count=invalid - MAX_FACTS)
                for entry in command_names[:MAX_FACTS]:
                    command(scope, "npm run " + entry, reference(source, declaration_line(text, entry)), entry)
                if len(command_names) > MAX_FACTS:
                    report("test_command_limit", path=path)
                if isinstance(data.get("main"), str):
                    verify_path(scope, [data["main"].removeprefix("./")], "file",
                                reference(source, declaration_line(text, "main")), "missing_entrypoint")
            elif name == "pyproject.toml":
                data = tomllib.loads(text)
                meta = optional_table(data, "project") or {}
                dynamic = meta.get("dynamic", [])
                if not isinstance(dynamic, list) or any(not isinstance(field, str) for field in dynamic):
                    raise ValueError("expected a list of dynamic project fields")
                if "version" in dynamic:
                    if "version" in meta:
                        raise ValueError("version is both static and dynamic")
                    dynamic_versions[scope].append(reference(source, declaration_line(text, "dynamic")))
                else:
                    implementations[scope].append((version_value(meta), source))
                tools = optional_table(data, "tool") or {}
                pytest = optional_table(tools, "pytest") or {}
                options = optional_table(pytest, "ini_options")
                if options is not None:
                    testpaths = options.get("testpaths", [])
                    if not isinstance(testpaths, list) or any(
                        not isinstance(path, str) or not path.strip() for path in testpaths
                    ):
                        raise ValueError("expected a list of test paths")
                    ref = reference(source, declaration_line(text, "testpaths"))
                    command(scope, "python -m pytest", ref, "pytest")
                    for target in testpaths[:MAX_FACTS]:
                        verify_path(scope, [target], "directory", ref, "missing_test_target")
                    if len(testpaths) > MAX_FACTS:
                        report("test_target_limit", path=path)
                scripts = optional_table(meta, "scripts") or {}
                for entry, target in sorted(scripts.items())[:MAX_FACTS]:
                    if isinstance(target, str) and re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*:[\w.]+", target):
                        module = target.split(":", 1)[0].replace(".", "/")
                        verify_path(scope, [prefix + module + suffix for prefix in ("", "src/")
                                            for suffix in (".py", "/__init__.py")], "file",
                                    reference(source, declaration_line(text, entry)), "missing_entrypoint")
                if len(scripts) > MAX_FACTS:
                    report("entrypoint_limit", path=path)
            elif name == "setup.cfg":
                config = parse_ini(text)
                for section, filename in (("tool:pytest", "pytest.ini"), ("tox:tox", "tox.ini")):
                    if config.has_section(section):
                        cmd, target = PARSED_BUILD_COMMANDS[filename]
                        command(scope, cmd, reference(source, 1), target, test_command=True)
            elif name in PARSED_BUILD_COMMANDS:
                validate_build_metadata(name, text)
                cmd, target = PARSED_BUILD_COMMANDS[name]
                command(scope, cmd, reference(source, 1), target, test_command=True)
            elif name in UNSUPPORTED_BUILD_TARGETS:
                unobservable_tests.add((scope, UNSUPPORTED_BUILD_TARGETS[name]))
                report("unsupported_target_metadata", path=path)
        except (ValueError, RecursionError, configparser.Error):
            if name in TARGET_METADATA:
                unavailable_scopes.add(scope)
            report("invalid_static_metadata", path=path)

    for scope, specs in sorted(specifications.items()):
        declared = defaultdict(list)
        for spec, source in specs:
            def ref(key):
                return reference(source, declaration_line(texts[source["path"]], key))

            for name, target in sorted(spec.get("entrypoints", {}).items()):
                verify_path(scope, [target], "file", ref("entrypoints"), "missing_entrypoint")
                if source["category"] == "specification" and source["authority"]["status"] == "trusted":
                    declared[f"entrypoint.{name}"].append((target, ref(name) if declaration_line(
                        texts[source["path"]], name) else ref("entrypoints")))
            for target in sorted(set(spec.get("test_targets", []))):
                key = (scope, target)
                if key not in available_declared_tests:
                    incomplete_target = scope in unavailable_scopes or key in unobservable_tests
                    code = "target_observation_unavailable" if incomplete_target else "missing_test_target"
                    report(code, target=target, references=[ref("test_targets")])
            if "version" in spec:
                if source["category"] == "specification" and source["authority"]["status"] == "trusted":
                    declared["version"].append((spec["version"], ref("version")))
                for metadata_ref in dynamic_versions[scope]:
                    report("version_observation_unavailable", references=[ref("version"), metadata_ref])
                for observed, metadata in implementations[scope]:
                    if isinstance(observed, str) and observed != spec["version"]:
                        report("version_mismatch", references=[
                            ref("version"), reference(metadata, declaration_line(texts[metadata["path"]], "version"))])
        for claims in declared.values():
            if len({value for value, _ in claims}) > 1:
                report("conflicting_bound_declaration", references=[ref for _, ref in claims])
    for source in sources:
        if source["category"] != "specification" or not source["path"].lower().endswith((".md", ".markdown")):
            continue
        for line, body in enumerate(texts[source["path"]].split("\n"), 1):
            match = PROSE_VERSION.fullmatch(body)
            if not match:
                continue
            for value, metadata in implementations[source["scope"]]:
                if isinstance(value, str) and value != match[1]:
                    report("review_candidate_version", references=[
                        reference(source, line), reference(metadata, declaration_line(
                            texts[metadata["path"]], "version"))])
    return commands


def authority_diagnostics(sources, report):
    groups = defaultdict(list)
    for source in sources:
        if source["authority"]["status"] == "trusted":
            groups[(source["scope"], source["category"])].append(source)
    for (_, category), candidates in groups.items():
        if category in {"normative", "specification"} and len(candidates) > 1:
            report("ambiguous_precedence", references=[reference(source) for source in candidates])


def andes_review(sources, texts, report):
    by_path = {source["path"]: source for source in sources}
    if any(path not in by_path or by_path[path]["sha256"] != sha for path, sha, *_ in ANDES_EVIDENCE):
        return []
    evidence = [reference(by_path[path], start, end) for path, _, start, end in ANDES_EVIDENCE]
    proposals = []
    for path, line, needle in ANDES_REVIEW:
        if path not in by_path:
            continue
        lines = texts[path].split("\n")
        if len(lines) >= line and needle in lines[line - 1]:
            refs = [reference(by_path[path], line), *evidence]
            report("review_candidate_installer_status", references=refs)
            proposals.append({"status": "recommendation", "summary": ANDES_WORDING, "references": refs})
    return proposals
