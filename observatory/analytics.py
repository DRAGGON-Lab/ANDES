"""Shared eligibility, measurement and report queries."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from statistics import median

from .contracts import Refusal, check_field, instant

DIMENSIONS = (
    "functional_correctness", "engineering_quality", "mathematical_correctness",
    "scientific_validity", "reproducibility", "human_understanding",
)
TOKEN_METRICS = ("input_tokens", "output_tokens", "cached_input_tokens", "reasoning_tokens", "total_tokens")
RESOURCE_METRICS = (*TOKEN_METRICS, "elapsed_time", "cpu_time", "memory", "bytes_read", "bytes_written",
                    "requests", "tool_calls")
FILTERS = ("project", "provenance", "environment", "deployment", "rigour", "learning_mode", "task",
           "experiment", "start", "end")
CATEGORICAL = {
    "provenance": {"observed", "human_feedback", "inferred", "simulated", "unknown"},
    "environment": {"native", "manual", "unknown"},
    "deployment": {"stable", "candidate", "unknown"},
    "rigour": {"L0", "L1", "L2", "L3", "unknown"},
    "learning_mode": {"learn", "pair", "delegate", "unknown"},
}


def payload(row):
    event = row["event"]
    return event["data"][event["provenance"]]


def verified_time(row):
    value = row["event"]["observation_time"].get("at")
    return instant(value) if value is not None else None


def metric(identity, title, definition, population, measured, value, window, *, unit="count", omission=None,
           provenance=None):
    if omission is None:
        omission = "not_observed" if value is None else "partial_coverage" if measured < population else None
    return {"id": identity, "title": title, "definition": definition,
            "eligible": population, "measured": measured, "value": value, "unit": unit, "window": window,
            "omission": omission,
            "provenance": provenance or []}


def measured_outcome(rows, family):
    return [item for item in rows if item["event"]["event_type"] == family
            and item["event"]["provenance"] in {"observed", "simulated"}]


def channels(rows):
    return sorted({row["provenance"] for row in rows})


def counter_measure(rows):
    """Measure one counter at one scope. Ambiguous and reset intervals are omitted."""
    by_epoch = defaultdict(list)
    for row in rows:
        by_epoch[row["event"].get("dimensions", {}).get("counter_epoch")].append(row)
    value = 0
    measured = set()
    basis = []
    for epoch_id, epoch in sorted(by_epoch.items(), key=lambda item: item[0] or ""):
        intervals = []
        semantics = {payload(row)["semantics"] for row in epoch}
        if len(semantics) != 1:
            continue
        if semantics == {"incremental"}:
            for row in epoch:
                sample = payload(row)["measurement"].get("value")
                if sample is not None:
                    value += sample
                    measured.add(row["sha256"])
                    intervals.append(row["event"]["observation_time"].get("at", ""))
            basis.append((epoch_id, "incremental", tuple(sorted(intervals))))
            continue
        timeline = defaultdict(list)
        for row in epoch:
            time = verified_time(row)
            if time is not None:
                timeline[time].append(row)
        previous = None
        for time, delivery in sorted(timeline.items()):
            samples = {payload(row)["measurement"].get("value") for row in delivery}
            sample = next(iter(samples)) if len(samples) == 1 else None
            if sample is None:
                previous = None
                continue
            if previous is not None and sample >= previous[0]:
                value += sample - previous[0]
                measured.update(previous[1])
                measured.update(row["sha256"] for row in delivery)
                intervals.append((previous[2], time))
            previous = sample, {row["sha256"] for row in delivery}, time
        basis.append((epoch_id, "cumulative", tuple(intervals)))
    return {"value": value if measured else None, "support": measured, "eligible": len(rows), "basis": tuple(basis),
            "measured": len(measured), "provenance": channels(rows) if all("provenance" in row for row in rows) else []}


def resource_scopes(rows):
    samples = defaultdict(list)
    paths = defaultdict(set)
    for row in rows:
        event = row["event"]
        if event["event_type"] != "resource_sample" or event["provenance"] not in {"observed", "simulated"}:
            continue
        sample = payload(row)
        scope = sample["scope"]
        namespace = event["project_id"]
        key = namespace, scope["kind"], scope["id"], sample["metric"]
        samples[key].append(row)
        session = event["session_id"]
        parent = (namespace, "project", namespace)
        if scope["kind"] == "project":
            paths[key].add(())
        elif scope["kind"] == "session":
            paths[key].add((parent,))
        elif scope["kind"] == "turn" and session:
            paths[key].add((parent, (namespace, "session", session)))
        else:
            paths[key].add(())
    result = {}
    for key, group in samples.items():
        result[key] = {**counter_measure(group), "ancestors": next(iter(paths[key])) if len(paths[key]) == 1 else (),
                       "ambiguous_scope": len(paths[key]) > 1 or key[1] == "operation"}
    for scope in {key[:3] for key in result}:
        input_sample = result.get((*scope, "input_tokens"))
        output_sample = result.get((*scope, "output_tokens"))
        if input_sample is None or output_sample is None:
            continue
        same_basis = (input_sample["ancestors"] == output_sample["ancestors"]
                      and input_sample["basis"] == output_sample["basis"]
                      and not (input_sample["ambiguous_scope"] or output_sample["ambiguous_scope"]))
        complete = same_basis and all(item["value"] is not None and item["eligible"] == item["measured"]
                                      for item in (input_sample, output_sample))
        result[*scope, "total_tokens"] = {
            "value": input_sample["value"] + output_sample["value"] if complete else None,
            "support": (input_sample["support"] | output_sample["support"]) if complete else set(),
            "eligible": 1, "measured": int(complete),
            "ancestors": input_sample["ancestors"] if same_basis else (),
            "ambiguous_scope": not same_basis,
            "provenance": sorted(set(input_sample["provenance"] + output_sample["provenance"])),
        }
    return result


def resource_rollup(scopes, name, rows):
    # A scope contributes only when no measured ancestor covers the same metric.
    group = {key[:3]: entry for key, entry in scopes.items() if key[-1] == name}
    included = {}
    ambiguous = []
    def complete(item):
        return item and not item["ambiguous_scope"] and item["value"] is not None and item["measured"] == item["eligible"]

    parents_with_measurements = {ancestor for item in group.values() if item["value"] is not None
                                 for ancestor in item["ancestors"]}
    for key, item in group.items():
        if any(complete(group.get(parent)) for parent in item["ancestors"]):
            continue
        has_child = key in parents_with_measurements and not complete(item)
        if item["ambiguous_scope"] or has_child:
            ambiguous.append({"project": key[0], "scope": key[1], "scope_id": key[2],
                              "value": item["value"], "measured": item["measured"], "eligible": item["eligible"]})
        elif item["value"] is not None:
            included[key] = item
    # Report comparable turn coverage independently of observation count.
    eligible_turns = {(row["project"], "turn", row["event"]["turn_id"]): row for row in rows
                      if row["event"]["turn_id"] and row["event"]["event_type"] in {"turn_started", "turn_completed"}}
    eligible_scopes = set(group) | set(eligible_turns)
    covered = set(included)
    for key in eligible_scopes:
        if key in group:
            ancestors = group[key]["ancestors"]
        elif key in eligible_turns:
            session = eligible_turns[key]["event"]["session_id"]
            ancestors = ((key[0], "session", session), (key[0], "project", key[0]))
        else:
            ancestors = ()
        if any(complete(included.get(parent)) for parent in ancestors):
            covered.add(key)
    partial = bool(eligible_scopes - covered or any(value["measured"] < value["eligible"] for value in included.values()))
    provenance = sorted({channel for item in included.values() for channel in item["provenance"]})
    return (sum(item["value"] for item in included.values()) if included else None,
            len(eligible_scopes), len(covered), partial, ambiguous, provenance)


def latest_github(facts):
    latest = {}
    for row in facts:
        if not row["kind"].startswith("github_"):
            continue
        key = row["project"], row["kind"], row["value"]["stable_id"]
        time = instant(row["value"]["observed_at"])
        if key not in latest or time > instant(latest[key]["value"]["observed_at"]):
            latest[key] = row
    return list(latest.values())


@dataclass(frozen=True)
class Window:
    start: str | None
    end: str | None

    def wire(self):
        return {"start": self.start, "end_exclusive": self.end}


class Query:
    def __init__(self, archive, projects, filters=None):
        filters = dict(filters or {})
        if set(filters) - set(FILTERS):
            raise Refusal("unknown_report_filter")
        self.filters = {key: value for key, value in filters.items() if value not in (None, "")}
        self.projects = sorted(set(projects))
        for project in self.projects:
            check_field("uuid", project)
        for key, values in CATEGORICAL.items():
            if key in self.filters and self.filters[key] not in values:
                raise Refusal("invalid_report_filter")
        for key, field in (("task", "id"), ("experiment", "uuid"), ("project", "uuid")):
            value = self.filters.get(key)
            if value is not None and value != "unknown":
                check_field(field, value)
        project = self.filters.get("project")
        if project and project not in self.projects:
            raise Refusal("project_outside_query_scope")
        selection = [project] if project else self.projects
        self.window = Window(self.filters.get("start"), self.filters.get("end"))
        self.start = instant(self.window.start) if self.window.start else None
        self.end = instant(self.window.end) if self.window.end else None
        if self.start and self.end and self.start >= self.end:
            raise Refusal("invalid_report_window")
        records, facts, self.dispositions = archive.snapshot(selection)
        self.archive = archive
        self.dataset = archive.dataset
        self.selection = selection
        bindings = {(row["project"], row["id"]): row["value"] for row in facts if row["kind"] == "binding"}
        self.events = []
        for record in records:
            event = record.event
            task = event["task"]
            binding = None
            if task["kind"] == "linked":
                key = "/".join(task[field] for field in ("task_id", "contract_sha256", "attempt_id", "attempt_sha256"))
                binding = bindings.get((event["project_id"], key))
            dimensions = event.get("dimensions", {})
            row = {
                "event": event, "id": event["event_id"], "project": event["project_id"], "sha256": record.sha256,
                "provenance": event["provenance"], "task": task.get("task_id", "unknown"),
                "task_key": task.get("contract_sha256"),
                "environment": dimensions.get("environment", "unknown"),
                "deployment": dimensions.get("deployment", "unknown"),
                "experiment": dimensions.get("experiment_id", "unknown"),
                "rigour": (binding or {}).get("rigour", "unknown"),
                "learning_mode": (binding or {}).get("learning_mode", "unknown"),
            }
            if self.eligible(row, verified_time(row)):
                self.events.append(row)
        self.facts = []
        contracts = {(row["project"], row["sha256"]): row["value"] for row in facts if row["kind"] == "task_contract"}
        for fact in facts:
            kind, value = fact["kind"], fact["value"]
            if kind in {"binding", "parent"}:
                continue
            task_pin = value.get("contract_sha256")
            contract = contracts.get((fact["project"], task_pin), {})
            row = {**fact, "provenance": value.get("provenance", "unknown"), "task": value.get("task_id", "unknown"),
                   "task_key": task_pin, "environment": "unknown", "deployment": "unknown", "experiment": "unknown",
                   "rigour": contract.get("rigour", "unknown"), "learning_mode": contract.get("learning_mode", "unknown")}
            time = value.get("observed_at")
            if self.eligible(row, instant(time) if time is not None else None):
                self.facts.append(row)
        cohorts = defaultdict(list)
        for row in self.events:
            key = (row["provenance"], row["environment"], row["deployment"], row["event"]["consent_ref"])
            if row["provenance"] in {"observed", "simulated"}:
                cohorts[key].append(row)
        self.resource_cohorts = [(key, group, resource_scopes(group)) for key, group in sorted(cohorts.items())]

    def eligible(self, row, time):
        if self.start and (time is None or time < self.start):
            return False
        if self.end and (time is None or time >= self.end):
            return False
        return all(row.get(key, "unknown") == value for key, value in self.filters.items()
                   if key not in {"start", "end"})

    def verification(self):
        superseded = {(row["project"], pin) for row in self.facts if row["kind"] == "task_contract"
                      if (pin := row["value"].get("supersedes"))}
        by_task = defaultdict(list)
        for row in self.facts:
            if row["kind"] == "verification" and (row["project"], row["task_key"]) not in superseded:
                by_task[row["project"], row["task"], row["task_key"]].append(row)
        result = []
        for rows in by_task.values():
            unique = [row for row in rows if not any(
                candidate["value"]["context_sha256"] == row["value"]["context_sha256"]
                and set(row["value"]["requires"]) < set(candidate["value"]["requires"]) for candidate in rows)]
            if len(unique) == 1:
                result.extend(unique)
                continue
            # Equally current or competing contexts can disagree.
            shared = {field: unique[0]["value"][field] if
                      all(row["value"][field] == unique[0]["value"][field] for row in unique) else None
                      for field in ("review_ready", "human_accepted", "resume_ready", "evidence_freshness")}
            result.append({**unique[0], "value": {**unique[0]["value"], **shared, "checks": []}})
        return result

    def accepted_tasks(self, tasks):
        superseded = {(row["project"], pin) for row in self.facts if row["kind"] == "task_contract"
                      if (pin := row["value"].get("supersedes"))}
        accepted = {(row["project"], row["task"], row["task_key"]) for row in self.facts
                    if row["kind"] == "acceptance" and (row["project"], row["task_key"]) not in superseded}
        by_task = defaultdict(set)
        for row in tasks:
            key = row["project"], row["task"], row["task_key"]
            outcome = row["value"]["human_accepted"]
            by_task[key[:2]].add((key[2], True if key in accepted else False if outcome is False else None))
        for project, task, pin in accepted:
            if not any(key == pin for key, _ in by_task[project, task]):
                by_task[project, task].add((pin, True))
        return [next(iter(states))[1] if len(states) == 1 else None for states in by_task.values()]

    def review_observations(self):
        reviews = defaultdict(lambda: defaultdict(list))
        for row in self.events:
            kind = row["event"]["event_type"]
            if kind in {"review_requested", "review_result", "review_resolved"}:
                cohort = (row["project"], row["provenance"], row["environment"], row["deployment"],
                          row["event"]["consent_ref"])
                reviews[*cohort, payload(row)["review_id"]][kind].append(row)
        return reviews

    def metrics(self):
        result = []
        window = self.window.wire()
        for name, title, family in (("turns", "Terminal turns", "turn_completed"),
                                     ("sessions", "Terminal sessions", "session_ended")):
            rows = measured_outcome(self.events, family)
            result.append(metric(name, title, f"Count eligible {family} event identities.",
                                 len(rows), len(rows), len(rows), window, provenance=channels(rows)))
        tasks = self.verification()
        decisions = self.accepted_tasks(tasks)
        known = [decision for decision in decisions if decision is not None]
        result.append(metric("accepted_tasks", "Human-accepted tasks", "Distinct current task dispositions from A3.1 caller authority.",
                             len(decisions), len(known), sum(known) if known else None, window,
                             provenance=["human_feedback"] if any(known) else ["observed"] if known else []))
        for name, title, field in (("review_ready", "Review-ready tasks", "review_ready"),
                                    ("resume_ready", "Resume-ready tasks", "resume_ready"),
                                    ("evidence_current", "Current evidence tasks", "evidence_freshness")):
            measured = [row for row in tasks if row["value"][field] not in {None, "unresolved", "unknown"}]
            value = sum(row["value"][field] in {True, "current"} for row in measured)
            result.append(metric(name, title, f"A3.1 caller-authorized {title.lower()} disposition.",
                                 len(tasks), len(measured), value if measured else None, window,
                                 provenance=["observed"] if measured else []))
        attempts = [row for row in self.facts if row["kind"] == "attempt"]
        completed = [row for row in attempts if row["value"]["outcome"] != "not_run"]
        result.append(metric("runtime_attempts", "Runtime attempts", "Explicit A3.1 attempt outcomes, independent of acceptance.",
                             len(attempts), len(completed), len(completed) if attempts else None, window,
                             provenance=channels(completed)))
        unit = {"elapsed_time": "milliseconds", "cpu_time": "milliseconds", "memory": "bytes",
                "bytes_read": "bytes", "bytes_written": "bytes", "requests": "count", "tool_calls": "count"}
        for name in RESOURCE_METRICS:
            groups = [(key, resource_rollup(scopes, name, rows)) for key, rows, scopes in self.resource_cohorts]
            cohorts = [{"provenance": key[0], "environment": key[1], "deployment": key[2],
                        "value": value, "eligible": eligible, "measured": measured, "partial": partial}
                       for key, (value, eligible, measured, partial, _, _) in groups if eligible]
            values = [item["value"] for item in cohorts if item["value"] is not None]
            value = values[0] if len(values) == 1 else None
            eligible = sum(item["eligible"] for item in cohorts)
            measured = sum(item["measured"] for item in cohorts)
            partial = any(item["partial"] for item in cohorts)
            isolated = [row for _, entry in groups for row in entry[4]]
            sources = sorted({source for _, entry in groups for source in entry[5]})
            definition = ("Inclusive input plus output, paired within one observed scope."
                          if name == "total_tokens" else "Eligible parent totals or nonoverlapping child measurements.")
            if name in {"cached_input_tokens", "reasoning_tokens"}:
                definition = "Reported subset of inclusive tokens. " + definition
            omission = ("mixed_cohorts" if len(values) > 1 else
                        "partial_coverage" if value is not None and partial else None)
            result.append({**metric(name, name.replace("_", " ").capitalize(), definition,
                                    eligible, measured, value, window, unit=unit.get(name, "tokens"),
                                    omission=omission, provenance=sources),
                           "cohorts": cohorts, "isolated_scopes": isolated})
        reviews = self.review_observations()
        review_times = defaultdict(list)
        for (_, provenance, environment, deployment, grant, _), review in reviews.items():
            duration = None
            requested, observed = review["review_requested"], review["review_result"]
            if len(requested) == len(observed) == 1:
                start, end = verified_time(requested[0]), verified_time(observed[0])
                if start and end and start <= end:
                    duration = round((end - start).total_seconds() * 1000)
            review_times[provenance, environment, deployment, grant].append(duration)
        review_cohorts = []
        for (provenance, environment, deployment, _), durations in sorted(review_times.items()):
            known = [duration for duration in durations if duration is not None]
            review_cohorts.append({"provenance": provenance, "environment": environment, "deployment": deployment,
                                   "eligible": len(durations), "measured": len(known),
                                   "value": median(known) if known else None})
        measured_cohorts = [entry for entry in review_cohorts if entry["measured"]]
        result.append({**metric(
            "review_duration", "Review duration", "Median time from a request to its result within one eligible cohort.",
            len(reviews), sum(entry["measured"] for entry in review_cohorts),
            measured_cohorts[0]["value"] if len(measured_cohorts) == 1 else None, window, unit="milliseconds",
            omission="mixed_cohorts" if len(measured_cohorts) > 1 else None,
            provenance=sorted({entry["provenance"] for entry in measured_cohorts})),
            "cohorts": review_cohorts,
        })
        github = latest_github(self.facts)
        gh_reviews = [row for row in github if row["kind"] == "github_review"]
        findings = [row["value"]["findings"] for row in gh_reviews if type(row["value"]["findings"]) is int]
        result.append(metric("review_findings", "GitHub review findings", "Sum of explicitly measured review finding counts.",
                             len(gh_reviews), len(findings), sum(findings) if findings else None, window,
                             provenance=["observed"] if findings else []))
        result.append(metric("monetary_cost", "Monetary cost", "Requires verifiable pricing, billing scope and attribution.",
                             0, 0, None, window, unit="currency", omission="not_available"))
        return result

    def quality(self):
        assessments = [row for row in self.facts if row["kind"] == "quality_assessment"]
        return [{"dimension": dim, "eligible": len(assessments), "statuses": dict(Counter(
            row["value"]["dimensions"][dim] for row in assessments))}
                for dim in DIMENSIONS]

    def proposals(self, rules=None):
        from .proposals import evaluate
        return evaluate(self, rules)

    def view(self, page, *, search="", offset=0, limit=20, task=None):
        if not 0 <= offset <= 100_000 or not 1 <= limit <= 100 or len(search) > 100:
            raise Refusal("invalid_pagination")
        if page == "overview":
            rows = [{"id": key, "title": key.replace("_", " "), "count": count}
                    for key, count in sorted(Counter(row["event"]["event_type"] for row in self.events).items())]
        elif page == "projects":
            rows = [{"id": project, "title": project, "events": sum(row["project"] == project for row in self.events),
                     "facts": sum(row["project"] == project for row in self.facts)} for project in self.selection]
        elif page == "tasks":
            rows = self.task_rows(task)
        elif page == "skills":
            rows = [{"id": skill, "title": skill, **counts} for skill, counts in self.skills().items()]
        elif page == "experiments":
            counts = Counter(row["experiment"] for row in self.events)
            rows = [{"id": key, "title": key if key != "unknown" else "Unattributed observations", "events": value}
                    for key, value in sorted(counts.items())]
        elif page == "opportunities":
            rows = self.proposals()
        elif page == "privacy":
            rows = [{"id": channel, "title": channel.replace("_", " "), "count": count}
                    for channel, count in sorted(Counter(row["provenance"] for row in self.events).items())]
        else:
            raise Refusal("unknown_report_view")
        search = search.casefold()
        rows = [row for row in rows if not search or search in str(row).casefold()]
        return {"dataset": self.dataset, "filters": self.filters, "projects": self.projects,
                "comparison": "exploratory", "total": len(rows), "rows": rows[offset:offset + limit],
                "metrics": self.metrics(), "quality": self.quality()}

    def skills(self):
        skills = defaultdict(Counter)
        for row in self.events:
            kind = row["event"]["event_type"]
            if kind in {"skill_invoked", "skill_loaded", "skill_use_inferred"}:
                skills[payload(row)["skill_id"]][kind] += 1
        return dict(sorted(skills.items()))

    def task_rows(self, target):
        tasks = defaultdict(lambda: {"events": [], "facts": []})
        for row in self.events:
            if row["task"] != "unknown":
                key = row["project"], row["task"], row["task_key"]
                event = row["event"]
                tasks[key]["events"].append({"id": row["id"], "sha256": row["sha256"], "kind": event["event_type"],
                                            "time": event["observation_time"], "recorded_at": event["recorded_at"],
                                            "provenance": row["provenance"], "payload": payload(row),
                                            "evidence": [{key: value for key, value in pin.items() if key != "locator"}
                                                         for pin in event.get("evidence", [])]})
        for row in self.facts:
            if row["task"] != "unknown":
                tasks[row["project"], row["task"], row["task_key"]]["facts"].append(row)
        result = []
        states = {(row["project"], row["task"], row["task_key"]): row["value"]
                  for row in self.verification()}
        for (project, task, contract), details in sorted(tasks.items()):
            identity = f"{project}/{task}/{contract}"
            if target and target != identity:
                continue
            verification = states.get((project, task, contract), {})
            summary = {"id": identity, "title": task, "project": project, "contract": contract,
                       "events": len(details["events"]), "facts": len(details["facts"]),
                       **{status: verification.get(status) for status in (
                           "review_ready", "human_accepted", "resume_ready", "evidence_freshness")}}
            if target:
                summary["timeline"] = sorted(details["events"], key=lambda item: (instant(item["recorded_at"]), item["id"]))
                summary["evidence"] = [{"kind": item["kind"], "sha256": item["sha256"], "value": item["value"]}
                                       for item in details["facts"]]
            result.append(summary)
        return result
