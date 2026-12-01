"""Owner-controlled SQLite archive with consent and lineage enforcement."""
from collections import defaultdict, deque
from contextlib import contextmanager
from datetime import timedelta
import hmac
import os
from pathlib import Path
import secrets
import sqlite3
import time
from uuid import uuid4

from validate_experience import SyntheticContext, attempt_key, check_states, contains_cycle, contract_key

from .contracts import (
    ADAPTERS, CATEGORIES, COLLECTOR_VERSION, EVENT_TYPES, LIVE, MAX_EVENTS, POLICY, POLICY_SHA256,
    TRANSACTION_BYTES, Record, Refusal, check_field, decode, digest, encode, instant, parse_event,
    require_clean, stamp, utc_now,
)
from .storage import canonical, check_private_file, private_directory

DATABASE = "observatory.sqlite3"
APPLICATION_ID = 0x414E4445
ARCHIVE_VERSION = 1
DEFAULT_CEILING = 1024 ** 3
SCHEMA = """
CREATE TABLE archive(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE projects(
    id TEXT PRIMARY KEY, path TEXT UNIQUE NOT NULL,
    device INTEGER NOT NULL, inode INTEGER NOT NULL,
    adapter TEXT NOT NULL, collector TEXT NOT NULL, active TEXT,
    institutional_pin TEXT,
    UNIQUE(device, inode)
);
CREATE TABLE grants(
    project TEXT NOT NULL REFERENCES projects(id),
    id TEXT NOT NULL, starts TEXT NOT NULL, ends TEXT NOT NULL,
    expires TEXT NOT NULL, revoked INTEGER NOT NULL DEFAULT 0,
    document BLOB NOT NULL, PRIMARY KEY(project, id)
);
CREATE TABLE events(
    project TEXT NOT NULL, id TEXT NOT NULL, sha256 TEXT NOT NULL, grant_id TEXT NOT NULL,
    recorded TEXT NOT NULL, state_id TEXT, parent_id TEXT, binding_id TEXT,
    raw BLOB NOT NULL, PRIMARY KEY(project, id)
);
CREATE INDEX event_state ON events(project, state_id);
CREATE INDEX event_parent ON events(project, parent_id);
CREATE INDEX event_time ON events(project, recorded);
CREATE INDEX event_grant ON events(project, grant_id);
CREATE TABLE suppression(
    project TEXT NOT NULL, grant_id TEXT NOT NULL, token TEXT NOT NULL, expires TEXT NOT NULL,
    PRIMARY KEY(project, grant_id, token)
);
CREATE TABLE facts(
    project TEXT NOT NULL, kind TEXT NOT NULL, id TEXT NOT NULL, sha256 TEXT NOT NULL,
    grant_id TEXT, data BLOB NOT NULL, PRIMARY KEY(project, kind, id)
);
CREATE INDEX fact_grant ON facts(project, grant_id);
CREATE TABLE dispositions(
    proposal TEXT NOT NULL, sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL, disposition TEXT NOT NULL, support BLOB NOT NULL
);
CREATE TABLE operator_actions(
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL, project TEXT NOT NULL, grant_id TEXT, at TEXT NOT NULL, approval TEXT
);
CREATE TABLE setup_receipts(project TEXT PRIMARY KEY, data BLOB NOT NULL);
CREATE TABLE setup_journal(project TEXT PRIMARY KEY, data BLOB NOT NULL);
"""


def state_columns(event):
    state = event.get("state", {})
    return state.get("state_id"), state.get("parent", {}).get("state_id")


def binding_id(event):
    task = event["task"]
    return "/".join(attempt_key(event["project_id"], task)[1:]) if task["kind"] == "linked" else None


def rooted_rows(rows):
    """Find row identities with a path to an available explicit root."""
    children = defaultdict(set)
    roots = set()
    for row in rows:
        state, parent = row["state_id"], row["parent_id"]
        if state is None:
            continue
        state_key = row["project"], state
        if parent is None:
            roots.add(state_key)
        else:
            children[row["project"], parent].add(state_key)
    queue = deque(roots)
    while queue:
        for child in children[queue.popleft()] - roots:
            roots.add(child)
            queue.append(child)
    return {row["id"] for row in rows if row["state_id"] is None or (row["project"], row["state_id"]) in roots}


def fact_closure(rows):
    requirements = {row["sha256"]: set(row["value"].get("requires", ())) for row in rows}
    dependents = defaultdict(set)
    ready = deque()
    for pin, parents in requirements.items():
        if not parents:
            ready.append(pin)
        for parent in parents:
            dependents[parent].add(pin)
    eligible = set()
    while ready:
        pin = ready.popleft()
        eligible.add(pin)
        for child in dependents[pin]:
            requirements[child].remove(pin)
            if not requirements[child]:
                ready.append(child)
    return eligible


def project_identity(path):
    path = canonical(path)
    if not path.is_dir() or not (path / ".git").exists():
        raise Refusal("expected_project_repository_root")
    info = path.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise Refusal("unsafe_project_root")
    return path, info.st_dev, info.st_ino


class Archive:
    def __init__(self, directory, *, clock=utc_now):
        self.directory = private_directory(directory)
        self.file = self.directory / DATABASE
        self._clock = clock
        self.dataset = None
        with self.connection() as connection:
            metadata = dict(connection.execute("SELECT key, value FROM archive"))
            self.dataset = metadata["dataset"]
            self.ceiling = int(metadata["ceiling"])
            self._key = bytes.fromhex(metadata["correlation_key"])
            self.policy_pin = metadata["policy_sha256"]
        if self.dataset not in {"synthetic", "live"} or self.policy_pin != POLICY_SHA256:
            raise Refusal("archive_policy_or_dataset_unsupported")

    @classmethod
    def init(cls, directory, dataset, *, ceiling=DEFAULT_CEILING, clock=utc_now):
        if dataset not in {"synthetic", "live"} or not 1024 ** 2 <= ceiling <= 1024 ** 4:
            raise Refusal("invalid_archive_configuration")
        directory = private_directory(directory, create=True)
        file = directory / DATABASE
        descriptor = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.close(descriptor)
        connection = sqlite3.connect(file)
        try:
            connection.executescript(f"""
                PRAGMA journal_mode=DELETE;
                PRAGMA auto_vacuum=FULL;
                BEGIN IMMEDIATE;
                PRAGMA application_id={APPLICATION_ID};
                PRAGMA user_version={ARCHIVE_VERSION};
                {SCHEMA}
            """)
            connection.executemany("INSERT INTO archive VALUES(?, ?)", {
                "dataset": dataset, "ceiling": str(ceiling),
                "policy_sha256": POLICY_SHA256, "correlation_key": secrets.token_hex(32),
            }.items())
            connection.commit()
        finally:
            connection.close()
        return cls(directory, clock=clock)

    @contextmanager
    def connection(self, *, write=False, timeout=0.6):
        private_directory(self.directory)
        check_private_file(self.file)
        for extension in ("-journal", "-wal", "-shm"):
            sidecar = self.file.with_name(self.file.name + extension)
            check_private_file(sidecar, optional=True)
            if extension != "-journal" and os.path.lexists(sidecar):
                raise Refusal("unsupported_archive_sidecar")
        connection = sqlite3.connect(self.file.as_uri() + "?mode=rw", uri=True, timeout=0)
        try:
            connection.row_factory = sqlite3.Row
            deadline = time.monotonic() + timeout
            # SQLite retries each lock within the same short budget, including the
            # journal recovery read and the transaction's commit.
            connection.execute(f"PRAGMA busy_timeout={max(0, int(timeout * 1000))}")
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA trusted_schema=OFF")
            connection.execute("PRAGMA secure_delete=ON")
            if (connection.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID
                    or connection.execute("PRAGMA user_version").fetchone()[0] != ARCHIVE_VERSION):
                raise Refusal("archive_version_unsupported")
            if connection.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                raise Refusal("archive_journal_unsupported")
            if write:
                page_size = connection.execute("PRAGMA page_size").fetchone()[0]
                # Reserve room for rollback pages plus per-page record headers.
                limit = (self.ceiling - 65536) // (2 * page_size + 16)
                current_max = connection.execute(f"PRAGMA max_page_count={limit}").fetchone()[0]
                if current_max > limit:
                    raise Refusal("archive_ceiling")
            connection.execute(f"PRAGMA busy_timeout={max(0, int((deadline - time.monotonic()) * 1000))}")
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield connection
            connection.execute(f"PRAGMA busy_timeout={max(0, int((deadline - time.monotonic()) * 1000))}")
            connection.commit()
        except sqlite3.Error as exc:
            code = getattr(exc, "sqlite_errorcode", 0) & 255
            if code in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
                raise Refusal("archive_busy") from None
            if code == sqlite3.SQLITE_FULL:
                raise Refusal("archive_ceiling") from None
            raise Refusal("archive_database_error") from None
        finally:
            connection.close()

    def now(self):
        return self._clock()

    def bind(self, project, path, adapter):
        self.require_live()
        check_field("uuid", project)
        if adapter not in ADAPTERS:
            raise Refusal("unknown_adapter")
        path, device, inode = project_identity(path)
        if self.directory.is_relative_to(path):
            raise Refusal("archive_overlaps_repository_or_managed_state")
        with self.connection(write=True) as db:
            previous = db.execute("SELECT * FROM projects WHERE id=?", (project,)).fetchone()
            identity = str(path), device, inode, adapter
            if previous and tuple(previous[field] for field in ("path", "device", "inode", "adapter")) != identity:
                raise Refusal("project_binding_conflict")
            if not previous:
                existing = db.execute("SELECT id FROM projects WHERE path=? OR (device=? AND inode=?)",
                                      (str(path), device, inode)).fetchone()
                if existing:
                    raise Refusal("project_path_already_bound")
                db.execute("INSERT INTO projects VALUES(?, ?, ?, ?, ?, ?, NULL, NULL)",
                           (project, *identity, str(uuid4())))

    def require_live(self):
        if self.dataset != "live":
            raise Refusal("live_archive_required")

    def bound(self, db, project):
        check_field("uuid", project)
        binding = db.execute("SELECT * FROM projects WHERE id=?", (project,)).fetchone()
        if not binding:
            raise Refusal("project_not_bound")
        path, device, inode = project_identity(Path(binding["path"]))
        if (device, inode) != (binding["device"], binding["inode"]):
            raise Refusal("project_binding_changed")
        return binding

    def grant(self, project, categories, ends, *, retention=None):
        self.require_live()
        now = self.now()
        ceiling = now + timedelta(days=POLICY["max_retention_days"])
        retention = ceiling if retention is None else retention
        if not now < min(ends, retention) <= max(ends, retention) <= ceiling:
            raise Refusal("invalid_grant_window")
        if not categories or not set(categories) <= set(CATEGORIES):
            raise Refusal("invalid_grant_categories")
        with self.connection(write=True) as db:
            binding = self.bound(db, project)
            document = {
                "project_id": project, "consent_ref": str(uuid4()),
                "collector": {"id": binding["collector"], "version": COLLECTOR_VERSION},
                "adapter": binding["adapter"], "policy_sha256": self.policy_pin,
                "policy_version": POLICY["version"], "schema_version": LIVE,
                "starts_at": stamp(now), "ends_at": stamp(ends), "retention_until": stamp(retention),
                "access": "controlled", "categories": sorted(set(categories)), "status": "granted",
                "event_types": sorted(set(categories) & set(EVENT_TYPES)),
            }
            db.execute("INSERT INTO grants VALUES(?, ?, ?, ?, ?, 0, ?)",
                       (project, document["consent_ref"], stamp(now), stamp(ends), stamp(min(ends, retention)),
                        encode(document)))
        return document

    def activate(self, project, grant_id, *, institutional_pin):
        self.require_live()
        check_field("uuid", grant_id)
        check_field("sha256", institutional_pin)
        with self.connection(write=True) as db:
            binding = self.bound(db, project)
            self._grant(db, project, grant_id, stamp(self.now()))
            if binding["adapter"] == "hooks":
                from .setup import check_receipt
                check_receipt(db, binding, verify_source=True)
            db.execute("UPDATE projects SET active=?, institutional_pin=? WHERE id=?",
                       (grant_id, institutional_pin, project))
            self.record_action(db, "activate", project, grant_id, institutional_pin)

    def suspend(self, project):
        self.require_live()
        check_field("uuid", project)
        with self.connection(write=True) as db:
            current = db.execute("SELECT active FROM projects WHERE id=?", (project,)).fetchone()
            if current is None:
                raise Refusal("project_not_bound")
            db.execute("UPDATE projects SET active=NULL, institutional_pin=NULL WHERE id=?", (project,))
            self.record_action(db, "suspend", project, current["active"])

    def revoke(self, project, grant_id):
        self.require_live()
        check_field("uuid", project)
        check_field("uuid", grant_id)
        with self.connection(write=True) as db:
            updated = db.execute("UPDATE grants SET revoked=1 WHERE project=? AND id=?", (project, grant_id))
            if updated.rowcount != 1:
                raise Refusal("grant_not_found")
            db.execute("UPDATE projects SET active=NULL, institutional_pin=NULL WHERE id=? AND active=?",
                       (project, grant_id))
            self.record_action(db, "revoke", project, grant_id)

    def record_action(self, db, kind, project, grant_id=None, approval=None):
        db.execute("INSERT INTO operator_actions(kind, project, grant_id, at, approval) VALUES(?, ?, ?, ?, ?)",
                   (kind, project, grant_id, stamp(self.now()), approval))

    def _grant(self, db, project, grant_id, now):
        row = db.execute("SELECT * FROM grants WHERE project=? AND id=?", (project, grant_id)).fetchone()
        if not row or row["revoked"] or not row["starts"] <= now < row["expires"]:
            raise Refusal("grant_missing_revoked_or_expired")
        grant = decode(row["document"])
        if grant["policy_sha256"] != self.policy_pin or grant["schema_version"] != LIVE:
            raise Refusal("grant_policy_or_contract_mismatch")
        return grant

    def collect_context(self, project, adapter, cwd):
        self.require_live()
        with self.connection() as db:
            binding = self.bound(db, project)
            if (binding["adapter"] != adapter or not Path(cwd).resolve().is_relative_to(Path(binding["path"]))
                    or not binding["active"] or not binding["institutional_pin"]):
                raise Refusal("native_adapter_disabled_or_unbound")
            if adapter == "hooks":
                from .setup import check_receipt
                check_receipt(db, binding)
            return self._grant(db, project, binding["active"], stamp(self.now()))

    def token(self, *fields):
        return hmac.digest(self._key, encode(fields), "sha256").hex()

    def _active_rows(self, db, project, now, *, raw=False):
        extra = ", e.raw" if raw else ""
        if self.dataset == "synthetic":
            return db.execute("SELECT e.* FROM events e WHERE project=? ORDER BY recorded, id",
                              (project,)).fetchall()
        facts = self._facts(db, project, now, ("binding", "parent"))
        rows = db.execute(f"""
            SELECT e.project, e.id, e.sha256, e.grant_id, e.recorded, e.state_id, e.parent_id, e.binding_id {extra}
              FROM events e JOIN grants g ON e.project=g.project AND e.grant_id=g.id
             WHERE e.project=? AND g.revoked=0 AND g.expires>? AND g.starts<=?
             ORDER BY e.recorded, e.id
        """, (project, now, now)).fetchall()
        return self._authorized_lineage_rows(project, rows, facts)

    def _authorized_lineage_rows(self, project, rows, facts):
        if self.dataset == "synthetic":
            return rows
        bindings = {item["id"]: item["value"] for item in facts if item["kind"] == "binding"}
        rows = [row for row in rows if row["binding_id"] is None or row["binding_id"] in bindings]
        parents = {contract_key(project, item["value"]["child"]): contract_key(project, item["value"]["parent"])
                   for item in facts if item["kind"] == "parent"}
        state_bindings = {row["state_id"]: bindings.get(row["binding_id"]) for row in rows if row["state_id"]}
        return [row for row in rows if self._parent_authorized(project, row, state_bindings, bindings, parents)]

    @staticmethod
    def _parent_authorized(project, row, state_bindings, bindings, parents):
        if row["parent_id"] is None or row["parent_id"] not in state_bindings:
            return True  # Rootedness checks that explicitly required ancestry exists.
        child, parent = bindings.get(row["binding_id"]), state_bindings[row["parent_id"]]
        if child is None or parent is None:
            return child is parent
        if child["task_id"] == parent["task_id"]:
            return True
        return parents.get(contract_key(project, child)) == contract_key(project, parent)

    def _live_context(self, db, project, grant, now):
        errors = set()
        facts = self._facts(db, project, now, ("binding", "parent"))
        bindings = [row["value"] for row in facts if row["kind"] == "binding"]
        bound_contracts = {contract_key(project, binding) for binding in bindings}
        parents = [row["value"] for row in facts if row["kind"] == "parent" and
                   all(contract_key(project, row["value"][side]) in bound_contracts for side in ("child", "parent"))]
        context = SyntheticContext({
            "as_of": now, "grants": [grant],
            "task_bindings": bindings, "parent_tasks": parents, "public_approvals": [],
        }, errors)
        require_clean(errors)
        return context

    def admit(self, payloads, *, synthetic=None, adapter="manual", timeout=0.6):
        if not 0 < len(payloads) <= MAX_EVENTS or sum(map(len, payloads)) > TRANSACTION_BYTES:
            raise Refusal("transaction_input_limit")
        if (self.dataset == "synthetic") != (synthetic is not None):
            raise Refusal("archive_context_mismatch")
        projects = defaultdict(dict)
        for raw in payloads:
            record = parse_event(raw)
            event = record.event
            if event["dataset"] != self.dataset:
                raise Refusal("archive_dataset_mismatch")
            project, event_id = record.key
            if projects[project].setdefault(event_id, record).sha256 != record.sha256:
                raise Refusal("event_identity_conflict")
        with self.connection(write=True, timeout=timeout) as db:
            now = stamp(self.now())
            count = 0
            for project, records in projects.items():
                context = synthetic
                if self.dataset == "live":
                    binding = self.bound(db, project)
                    if not binding["active"] or not binding["institutional_pin"]:
                        raise Refusal("collection_disabled")
                    if adapter == "manual" and binding["adapter"] != "manual":
                        if any(record.event.get("dimensions", {}).get("environment") == "native"
                               for record in records.values()):
                            raise Refusal("manual_import_cannot_claim_native_adapter")
                    elif binding["adapter"] != adapter:
                        raise Refusal("collection_wrong_adapter")
                    grant = self._grant(db, project, binding["active"], now)
                    context = self._live_context(db, project, grant, now)
                count += self._admit_project(db, project, records, context, now, native=adapter != "manual")
            return count

    def _admit_project(self, db, project, records, context, now, *, native):
        errors = set()
        pending = []
        for event_id, record in records.items():
            event = record.event
            context.check_consent(event, errors)
            context.check_task(event, errors)
            previous = db.execute("SELECT sha256, raw FROM events WHERE project=? AND id=?",
                                  (project, event_id)).fetchone()
            if previous and previous["sha256"] != record.sha256:
                old_event = decode(previous["raw"])
                if not native or old_event != {**event, "recorded_at": old_event["recorded_at"]}:
                    raise Refusal("event_identity_conflict")
            token = self.token(project, event["consent_ref"], event_id)
            if db.execute("""
                SELECT 1 FROM suppression WHERE project=? AND grant_id=? AND token=? AND expires>?
            """, (project, event["consent_ref"], token, now)).fetchone():
                raise Refusal("deleted_event_replay")
            if not previous:
                pending.append((project, event_id, record.sha256, event["consent_ref"], stamp(instant(event["recorded_at"])),
                                *state_columns(event), binding_id(event), record.raw))
        require_clean(errors)
        if any(record.event.get("state") for record in records.values()):
            existing = self._active_rows(db, project, now, raw=True)
            allowed = rooted_rows(existing)
            graph = [decode(row["raw"]) for row in existing if row["id"] in allowed
                     and row["state_id"] is not None and row["id"] not in records]
            graph.extend(record.event for record in records.values())
            check_states(graph, context.parent_tasks, errors)
            # A state that lost its authorized definitions cannot reactivate a
            # branch through a later delivery under another grant.
            authorized_states = {row["state_id"] for row in existing if row["id"] in allowed}
            for state in {item[5] for item in pending} - authorized_states - {None}:
                if db.execute("SELECT 1 FROM events WHERE project=? AND state_id=?", (project, state)).fetchone():
                    errors.add(("unavailable_state_identity", "event/state"))
            require_clean(errors)
        db.executemany("INSERT INTO events VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)", pending)
        return len(pending)

    def events(self, projects):
        return self.snapshot(projects)[0]

    def snapshot(self, projects):
        events, facts, dispositions = [], [], {}
        with self.connection() as db:
            now = stamp(self.now())
            for project in sorted(set(projects)):
                check_field("uuid", project)
                rows = self._active_rows(db, project, now, raw=True)
                allowed = rooted_rows(rows)
                for row in rows:
                    if row["id"] in allowed:
                        record = Record(row["raw"], digest(row["raw"]), decode(row["raw"]))
                        if (record.sha256 != row["sha256"] or record.key != (row["project"], row["id"])
                                or (*state_columns(record.event), binding_id(record.event)) !=
                                (row["state_id"], row["parent_id"], row["binding_id"])):
                            raise Refusal("archive_digest_or_identity_mismatch")
                        events.append(record)
                facts.extend(self._facts(db, project, now))
            for row in db.execute("SELECT proposal, disposition FROM dispositions ORDER BY sequence"):
                dispositions[row["proposal"]] = row["disposition"]
        return events, facts, dispositions

    def projects(self):
        with self.connection() as db:
            return sorted({row[0] for row in db.execute("""
                SELECT id FROM projects UNION SELECT project FROM events UNION SELECT project FROM facts
            """)})

    def _facts(self, db, project, now, kinds=()):
        sql = """
            SELECT f.* FROM facts f LEFT JOIN grants g ON f.project=g.project AND f.grant_id=g.id
            WHERE f.project=? AND (f.grant_id IS NULL OR (g.revoked=0 AND g.starts<=? AND g.expires>?))
        """
        args = [project, now, now]
        rows = [{"project": project, "kind": row["kind"], "id": row["id"],
                 "sha256": row["sha256"], "value": decode(row["data"])}
                for row in db.execute(sql + " ORDER BY f.kind, f.id", args)]
        available = fact_closure(rows)
        return [row for row in rows if row["sha256"] in available and (not kinds or row["kind"] in kinds)]

    def store_facts(self, project, facts, *, category, synthetic=False):
        check_field("uuid", project)
        if (self.dataset == "synthetic") != synthetic or not 0 < len(facts) <= MAX_EVENTS:
            raise Refusal("invalid_fact_import")
        entries = [(kind, identity, pin, encode(value)) for kind, identity, pin, value in facts]
        if sum(len(entry[-1]) for entry in entries) > TRANSACTION_BYTES:
            raise Refusal("fact_transaction_input_limit")
        with self.connection(write=True) as db:
            grant_id = None
            if not synthetic:
                binding = self.bound(db, project)
                grant_id = binding["active"]
                if not grant_id or not binding["institutional_pin"]:
                    raise Refusal("collection_disabled")
                grant = self._grant(db, project, grant_id, stamp(self.now()))
                if category not in grant["categories"]:
                    raise Refusal("fact_category_outside_consent")
            now = stamp(self.now())
            current = self._facts(db, project, now)
            pending = [{"kind": kind, "sha256": pin, "value": decode(data)} for kind, _, pin, data in entries]
            if not synthetic and any(item["value"].get("observed_at")
                                     and instant(item["value"]["observed_at"]) > self.now() for item in pending):
                raise Refusal("fact_time_in_future")
            available = fact_closure([*current, *pending])
            if any(row["sha256"] not in available for row in pending):
                raise Refusal("fact_ancestry_missing_or_ambiguous")
            edges = {}
            for row in [*current, *pending]:
                relation = row["value"]
                if row["kind"] == "parent":
                    child = contract_key(project, relation["child"])
                    parent = contract_key(project, relation["parent"])
                    if edges.setdefault(child, parent) != parent:
                        raise Refusal("fact_parent_ambiguous")
            if contains_cycle(edges):
                raise Refusal("fact_parent_cycle")
            count = 0
            for kind, identity, pin, data in entries:
                previous = db.execute("SELECT sha256, data, grant_id FROM facts WHERE project=? AND kind=? AND id=?",
                                      (project, kind, identity)).fetchone()
                if previous:
                    if tuple(previous) != (pin, data, grant_id):
                        raise Refusal("fact_identity_conflict")
                    continue
                if grant_id is not None and db.execute("""
                    SELECT 1 FROM suppression WHERE project=? AND grant_id=? AND token=?
                """, (project, grant_id, self.token(project, grant_id, kind, identity))).fetchone():
                    raise Refusal("deleted_fact_replay")
                db.execute("INSERT INTO facts VALUES(?, ?, ?, ?, ?, ?)",
                           (project, kind, identity, pin, grant_id, data))
                count += 1
            return count

    def remove(self, project, selected, *, approval=None, expired=False, facts=()):
        check_field("uuid", project)
        if len(selected) + len(facts) > MAX_EVENTS:
            raise Refusal("selection_count_limit")
        for event_id in selected:
            check_field("uuid", event_id)
        with self.connection(write=approval is not None) as db:
            now = stamp(self.now())
            rows = db.execute("SELECT project, id, sha256, grant_id, state_id, parent_id, binding_id, length(raw) AS size FROM events WHERE project=?",
                              (project,)).fetchall()
            grants = {row["id"]: row for row in db.execute("SELECT * FROM grants WHERE project=?", (project,))}
            fact_rows = db.execute("SELECT kind, id, sha256, grant_id, data FROM facts WHERE project=?", (project,)).fetchall()
            available = {row["id"] for row in self._active_rows(db, project, now)}
            targets = set(selected)
            fact_targets = set(facts)
            if not targets <= {row["id"] for row in rows} or not fact_targets <= {
                    (row["kind"], row["id"]) for row in fact_rows}:
                raise Refusal("selection_not_found")
            if expired:
                targets.update(row["id"] for row in rows if row["id"] not in available)
                for row in fact_rows:
                    grant = grants.get(row["grant_id"])
                    if grant and (grant["revoked"] or grant["expires"] <= now):
                        fact_targets.add((row["kind"], row["id"]))
            # Preserve only branches still rooted after removal. Eligibility and
            # physical removal each use the ancestry available to that operation.
            active = [row for row in rows if row["id"] in available]
            active_before = rooted_rows(active)
            projected_facts = [{**dict(row), "value": decode(row["data"])} for row in fact_rows]
            kept = fact_closure([row for row in projected_facts if (row["kind"], row["id"]) not in fact_targets])
            active_facts = self._facts(db, project, now)
            active_kept = fact_closure([row for row in active_facts if (row["kind"], row["id"]) not in fact_targets
                                        and row["sha256"] in kept])
            lost_active = {row["sha256"] for row in active_facts} - active_kept
            if expired:
                lost_active.update({row["sha256"] for row in projected_facts}
                                   - {row["sha256"] for row in active_facts})
            removed_facts = [row for row in fact_rows if row["sha256"] not in kept or row["sha256"] in lost_active
                             or (row["kind"], row["id"]) in fact_targets]
            removed_bindings = {row["id"] for row in removed_facts if row["kind"] == "binding"}
            targets.update(row["id"] for row in rows if row["binding_id"] in removed_bindings)
            if expired:
                targets |= available - active_before
            retained_facts = [row for row in projected_facts if row["sha256"] in kept - lost_active]
            physical_before = self._authorized_lineage_rows(project, rows, projected_facts)
            physical_after = self._authorized_lineage_rows(project, [row for row in rows if row["id"] not in targets],
                                                           retained_facts)
            targets |= rooted_rows(physical_before) - rooted_rows(physical_after)
            active_after = self._authorized_lineage_rows(project, [row for row in active if row["id"] not in targets],
                                                         [row for row in active_facts if row["sha256"] in active_kept])
            targets |= active_before - rooted_rows(active_after)
            removed = sorted((row for row in rows if row["id"] in targets), key=lambda row: row["id"])
            removed_facts.sort(key=lambda row: (row["kind"], row["id"]))
            plan = {"operation": "prune" if expired else "delete", "project": project,
                    "records": [{"id": row["id"], "sha256": row["sha256"]} for row in removed],
                    "facts": [{key: row[key] for key in ("kind", "id", "sha256")} for row in removed_facts]}
            size = sum(row["size"] for row in removed) + sum(len(row["data"]) for row in removed_facts)
            plan["size_bytes"] = size
            plan["within_transaction_limit"] = len(removed) + len(removed_facts) <= MAX_EVENTS and size <= TRANSACTION_BYTES
            plan["sha256"] = digest(encode(plan))
            if approval is None:
                return plan
            if not hmac.compare_digest(approval, plan["sha256"]):
                raise Refusal("stale_removal_approval")
            if not plan["within_transaction_limit"]:
                raise Refusal("removal_transaction_limit_select_smaller_leaf_batches")
            for row in removed:
                self._suppress(db, grants, row, now, (row["id"],), project)
                db.execute("DELETE FROM events WHERE project=? AND id=?", (project, row["id"]))
            for row in removed_facts:
                self._suppress(db, grants, row, now, (row["kind"], row["id"]), project)
                db.execute("DELETE FROM facts WHERE project=? AND kind=? AND id=?", (project, row["kind"], row["id"]))
            db.execute("DELETE FROM suppression WHERE expires<=?", (now,))
            self.record_action(db, plan["operation"], project)
            removed_pins = {row["sha256"] for row in [*removed, *removed_facts]}
            for row in db.execute("SELECT proposal, support FROM dispositions").fetchall():
                if removed_pins.intersection(decode(row["support"])):
                    db.execute("DELETE FROM dispositions WHERE proposal=?", (row["proposal"],))
            return plan

    def _suppress(self, db, grants, row, now, identity, project):
        grant_id = row["grant_id"]
        grant = grants.get(grant_id)
        if grant and grant["expires"] > now:
            db.execute("INSERT OR IGNORE INTO suppression VALUES(?, ?, ?, ?)",
                       (project, grant_id, self.token(project, grant_id, *identity), grant["expires"]))

    def reconstruct(self, approval=None):
        with self.connection(write=approval is not None) as db:
            changes = []
            for row in db.execute("SELECT * FROM events ORDER BY project, id"):
                record = parse_event(row["raw"])
                if record.sha256 != row["sha256"] or record.key != (row["project"], row["id"]):
                    raise Refusal("archive_digest_or_identity_mismatch")
                event = record.event
                fields = (event["consent_ref"], stamp(instant(event["recorded_at"])), *state_columns(event), binding_id(event))
                if fields != tuple(row[key] for key in ("grant_id", "recorded", "state_id", "parent_id", "binding_id")):
                    changes.append((*fields, *record.key))
            result = {"schema_version": ARCHIVE_VERSION, "operation": "reconstruct", "changes": changes}
            result["sha256"] = digest(encode(result))
            if approval is not None:
                if not hmac.compare_digest(approval, result["sha256"]):
                    raise Refusal("stale_reconstruction_approval")
                db.executemany("""
                    UPDATE events SET grant_id=?, recorded=?, state_id=?, parent_id=?, binding_id=? WHERE project=? AND id=?
                """, changes)
                db.execute("REINDEX")
            return result
