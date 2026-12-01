"""Versioned descriptive rules and audited dispositions."""
from collections import defaultdict
from statistics import median

from .analytics import latest_github, payload
from .contracts import Refusal, check_field, decode, digest, encode, stamp

DEFAULT_RULES = {
    "schema_version": "1.0.0", "rule_version": "1.0.0",
    "eligible_minimum": 5, "support_minimum": 3, "outlier_minimum": 10, "outlier_ratio": 2,
}
DISPOSITIONS = ("investigate", "accepted", "dismissed", "deferred")
RULES = {
    "review_cycles": ("Repeated review findings", "Review criteria may become clear late in the task.",
                      "Differences in task complexity or incomplete review metadata.",
                      "Compare a checklist against the current review process on comparable tasks."),
    "corrections": ("Repeated researcher corrections", "An earlier scope or intent check may reduce corrections.",
                    "Corrections may reflect legitimate changes in the task.",
                    "Compare correction frequency under the same task mix and learning mode."),
    "verification_failures": ("Repeated verification failures", "Earlier checks may detect a recurring defect.",
                              "The environment or fixture may explain the failures.",
                              "Reproduce the failures on pinned inputs before redesigning the check."),
    "evidence_gaps": ("Missing or stale evidence", "Evidence may be detached from its current source or inputs.",
                      "The collection or import may omit available evidence.",
                      "Compare a pinned handoff against the available check receipts."),
    "orientation_overhead": ("Repeated orientation overhead", "Repeated context recovery may duplicate verified work.",
                             "Some projects may legitimately require more discovery.",
                             "Measure orientation and execution separately for matched attempts."),
    "scope_friction": ("Repeated scope corrections", "Scope boundaries may be hard to recover during execution.",
                       "Researchers may have adjusted scope after work started.",
                       "Compare original scope pins and the timing of the corrections in a reviewed sample."),
    "coverage_gaps": ("Repeated measurement gaps", "The adapter may omit a needed resource counter.",
                      "Timestamps, consent or source gaps may explain missing values.",
                      "Repeat a controlled run with independently measured counters and the same consent."),
    "resource_outliers": ("Resource outliers", "A small number of comparable turns may drive resource use.",
                          "Task difficulty, caching or interrupted collection may explain the values.",
                          "Repeat matched runs and compare turn-scoped quantities with a pinned baseline."),
}


def validate_rules(document):
    if (not isinstance(document, dict) or document.keys() != DEFAULT_RULES.keys()
            or document["schema_version"] != "1.0.0"
            or not isinstance(document["rule_version"], str)):
        raise Refusal("unsupported_proposal_rules")
    check_field("version", document["rule_version"])
    for name in ("eligible_minimum", "support_minimum", "outlier_minimum", "outlier_ratio"):
        if type(document[name]) is not int or not 1 <= document[name] <= 1000:
            raise Refusal("invalid_proposal_threshold")
    if document["support_minimum"] > document["eligible_minimum"] or document["outlier_ratio"] < 2:
        raise Refusal("invalid_proposal_threshold")
    return document


def cohort(row):
    return {name: row[name] for name in ("project", "environment", "deployment", "rigour", "learning_mode")}


def grouped(rows, classify):
    groups = defaultdict(list)
    for row, result in rows:
        group = classify(row)
        groups[encode(group)].append((row, result))
    return groups


def review_cycles(query):
    for values in query.review_observations().values():
        results = values["review_result"]
        if len(results) == 1:
            row = results[0]
            yield row, payload(row)["outcome"] == "findings"
        elif values["review_requested"]:
            yield values["review_requested"][0], None


def github_reviews(query):
    for row in latest_github(query.facts):
        if row["kind"] == "github_review":
            result = row["value"]["findings"]
            yield row, result > 0 if type(result) is int else None


def evaluate(query, rules=None):
    rules = validate_rules(DEFAULT_RULES if rules is None else rules)
    proposals = []

    def collect(name, rows, classify, *, outlier=False, threshold=None):
        for population, items in grouped(rows, classify).items():
            group = decode(population)
            counted = [item for item, result in items if result is not None]
            supporting = [item for item, result in items if result is True]
            floor = rules["outlier_minimum"] if outlier else rules["eligible_minimum"]
            minimum = 1 if outlier else rules["support_minimum"]
            if len(items) < floor or len(supporting) < minimum or (outlier and len(counted) < floor):
                continue
            support = sorted({item["sha256"] for item in supporting})
            # Every eligible record can affect thresholds, coverage or the median.
            dependency = sorted({item["sha256"] for item, _ in items})
            version = rules["rule_version"] + "/" + digest(encode(rules))
            window = query.window.wire()
            identity = digest(encode([name, version, query.dataset, group, window, support, dependency]))
            title, hypothesis, alternative, validation = RULES[name]
            proposals.append({
                "id": identity, "title": title, "rule": name, "rule_version": version,
                "dataset": query.dataset, "population": group, "window": window,
                "eligible": len(items), "measured": len(counted), "supporting": len(supporting),
                "support_pins": support, "population_pins": dependency,
                "missing": len(items) - len(counted), "threshold": threshold,
                "hypothesis": hypothesis, "alternatives": [alternative], "validation_plan": validation,
                "invariants": ["Keep accepted evidence and authorization criteria fixed.",
                               "Preserve consent and exact provenance for all comparison data."],
                "expected_benefit": "Reduced recurrence or improved measurement if the hypothesis is supported.",
                "expected_cost": "Maintainer time to reproduce, compare and review.",
                "disposition": query.dispositions.get(identity, "proposed"),
            })

    classify = lambda row: {**cohort(row), "provenance": row["provenance"]}
    collect("review_cycles", review_cycles(query), lambda row: {**classify(row), "source": "event"})
    collect("review_cycles", github_reviews(query), lambda row: {**classify(row), "source": "github"})
    corrections = [row for row in query.events if row["event"]["event_type"] in
                   {"human_correction", "human_approval"} and row["provenance"] in {"human_feedback", "simulated"}]
    collect("corrections", [(row, row["event"]["event_type"] == "human_correction") for row in corrections], classify)
    collect("scope_friction", [(row, row["event"]["event_type"] == "human_correction"
                               and payload(row)["target"] == "scope") for row in corrections], classify)
    verification = query.verification()
    collect("evidence_gaps", [(row, row["value"]["evidence_freshness"] != "current"
                              if row["value"]["evidence_freshness"] is not None else None)
                             for row in verification], classify)
    checks = []
    for row in verification:
        for check in row["value"]["checks"]:
            checks.append(({**row, "check": check["check_id"]},
                           check["outcome"] != "succeeded" if check["current"] else None))
    collect("verification_failures", checks, lambda row: {**classify(row), "check": row["check"]})
    samples = [row for row in query.events if row["event"]["event_type"] == "resource_sample"
               and row["provenance"] in {"observed", "simulated"}]
    collect("coverage_gaps", [(row, "value" not in payload(row)["measurement"]) for row in samples],
            lambda row: {**classify(row), "metric": payload(row)["metric"], "scope": payload(row)["scope"]["kind"]})

    turn_samples = defaultdict(list)
    by_pin = {row["sha256"]: row for row in samples}
    scoped = ((cohort_key, key, value) for cohort_key, _, scopes in query.resource_cohorts
              for key, value in scopes.items())
    for cohort_key, (_, kind, _, name), values in scoped:
        if kind != "turn" or values["value"] is None or values["eligible"] != values["measured"]:
            continue
        contributors = [by_pin[pin] for pin in sorted(values["support"])]
        if not contributors or len({encode(classify(row)) for row in contributors}) != 1:
            continue
        if any(row["event"].get("dimensions", {}).get("activity") != "orientation" for row in contributors):
            activity = "unknown"
        else:
            activity = "orientation"
        group = encode({**classify(contributors[0]), "metric": name, "activity": activity,
                        "consent_cohort": cohort_key[3], "task": contributors[0]["task"]})
        # A digest of several source rows would be a non-reconstructible support
        # pin. Keep a turn-level observation only where one normalized row
        # measures the entire scope.
        if len(contributors) == 1:
            turn_samples[group].append((contributors[0], values["value"]))

    for group, observations in turn_samples.items():
        typical = median(value for _, value in observations)
        population = decode(group)
        if typical > 0:
            threshold = typical * rules["outlier_ratio"]
            classified = [(row, value > threshold) for row, value in observations]
            collect("resource_outliers", classified, lambda _: population, outlier=True, threshold=threshold)
            if population["activity"] == "orientation" and population["metric"] == "elapsed_time":
                collect("orientation_overhead", classified, lambda _: population, threshold=threshold)
    return sorted(proposals, key=lambda row: (row["title"], row["id"]))


def disposition(query, proposal_id, value, rules=None):
    if value not in DISPOSITIONS:
        raise Refusal("invalid_proposal_disposition")
    proposal = next((row for row in query.proposals(rules) if row["id"] == proposal_id), None)
    if proposal is None:
        raise Refusal("proposal_unavailable_under_filter")
    with query.archive.connection(write=True) as db:
        from .archive import rooted_rows

        eligible = set()
        now = stamp(query.archive.now())
        for project in query.selection:
            rows = query.archive._active_rows(db, project, now)
            rooted = rooted_rows(rows)
            eligible.update(row["sha256"] for row in rows if row["id"] in rooted)
            eligible.update(row["sha256"] for row in query.archive._facts(db, project, now))
        if not set(proposal["population_pins"]) <= eligible:
            raise Refusal("proposal_support_changed")
        db.execute("INSERT INTO dispositions(proposal, at, disposition, support) VALUES(?, ?, ?, ?)",
                   (proposal_id, stamp(query.archive.now()), value, encode(proposal["population_pins"])))
    return {**proposal, "disposition": value}


def sanitized_proposal(proposal):
    return {key: proposal[key] for key in (
        "id", "title", "rule", "rule_version", "dataset", "window", "eligible", "measured", "supporting",
        "missing", "hypothesis", "alternatives", "validation_plan", "invariants",
        "expected_benefit", "expected_cost", "disposition",
    )}
