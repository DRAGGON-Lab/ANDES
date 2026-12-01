"use strict";

const pages = {
  overview: ["Overview", "Observation summary", "Runtime activity, resource measurements and evidence coverage."],
  projects: ["Projects", "Archive scope", "Projects authorized for this browser session."],
  tasks: ["Tasks", "Task evidence", "Follow runtime attempts, evidence pins and human dispositions."],
  skills: ["Skills", "Skill observations", "Invocation, confirmed loading and inferred use have separate counts."],
  experiments: ["Experiments", "Exploratory comparisons", "Observations grouped by explicit experiment attribution."],
  opportunities: ["Improvement opportunities", "Descriptive proposals", "Comparable observations with a proposed next check."],
  privacy: ["Data and privacy", "Local archive", "Observation provenance and measurement omissions in the current selection."],
};
const state = { view: "overview", filters: {}, search: "", offset: 0, target: null, request: null };
const limit = 20;
const $ = (id) => document.getElementById(id);
const number = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });

function node(tag, value, className) {
  const item = document.createElement(tag);
  if (value !== undefined) item.textContent = value;
  if (className) item.className = className;
  return item;
}

function words(value) {
  return typeof value === "string" ? value.replaceAll("_", " ").replaceAll("-", " ") : value;
}

function visible(value) {
  if (value === null || value === undefined || value === "") return "Unknown";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "number") return number.format(value);
  return typeof value === "object" ? JSON.stringify(value, null, 2) : value;
}

function panel(title) {
  const section = node("section", undefined, "panel");
  section.append(node("h2", title));
  return section;
}

function table(headers, rows) {
  const wrap = node("div", undefined, "table-wrap");
  const grid = node("table");
  const head = grid.createTHead().insertRow();
  headers.forEach((heading) => {
    const cell = node("th", heading);
    cell.scope = "col";
    head.append(cell);
  });
  const body = grid.createTBody();
  rows.forEach((values) => {
    const row = body.insertRow();
    values.forEach((value) => {
      const cell = row.insertCell();
      cell.append(value instanceof Node ? value : document.createTextNode(visible(value)));
    });
  });
  wrap.append(grid);
  return wrap;
}

function facts(entries) {
  const list = node("dl", undefined, "data-list");
  for (const [label, value] of entries) {
    list.append(node("dt", label), node("dd", visible(value)));
  }
  return list;
}

function cards(metrics) {
  const grid = node("div", undefined, "metrics");
  for (const id of ["turns", "sessions", "total_tokens", "accepted_tasks"]) {
    const metric = metrics.find((item) => item.id === id);
    if (!metric) continue;
    const tile = node("section", undefined, "metric");
    tile.append(node("h2", metric.title), node("strong", visible(metric.value)),
      node("span", `${metric.measured} of ${metric.eligible} measured`));
    grid.append(tile);
  }
  return grid;
}

function measurementTable(metrics, names, title) {
  const root = panel(title);
  const rows = metrics.filter((item) => names.includes(item.id)).map((metric) => [
    metric.title, visible(metric.value), `${metric.measured} / ${metric.eligible}`,
    metric.omission ? words(metric.omission) : "Measured",
  ]);
  root.append(table(["Metric", "Value", "Measured / eligible", "Coverage"], rows));
  return root;
}

function bars(rows) {
  const chart = panel("Event families");
  if (!rows.length) {
    chart.append(node("p", "No observations match these filters.", "empty"));
    return chart;
  }
  const highest = Math.max(...rows.map((row) => row.count));
  for (const [index, row] of rows.entries()) {
    const line = node("div", undefined, "bar");
    const label = node("label", row.title);
    const bar = node("meter");
    bar.id = `family-${index}`;
    label.htmlFor = bar.id;
    bar.min = 0;
    bar.max = Math.max(1, highest);
    bar.value = row.count;
    const count = node("span", visible(row.count));
    count.setAttribute("aria-hidden", "true");
    line.append(label, bar, count);
    chart.append(line);
  }
  return chart;
}

function overview(data) {
  const grid = node("div", undefined, "panels");
  grid.append(bars(data.rows),
    measurementTable(data.metrics, ["input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens",
      "review_duration", "review_findings", "monetary_cost"], "Resource and review coverage"));
  $("results").append(cards(data.metrics), grid);
  const quality = panel("Quality dimensions");
  quality.append(table(["Dimension", "Assessments", "Statuses"], data.quality.map((entry) => [
    words(entry.dimension), entry.eligible,
    Object.entries(entry.statuses).map(([status, count]) => `${words(status)} (${count})`).join(", "),
  ])));
  const methods = node("details");
  methods.append(node("summary", "Metric definitions and provenance"));
  const definitions = data.metrics.map((m) => [
    m.title, m.definition, `${m.measured} / ${m.eligible}`,
    m.provenance.join(", ") || "Unknown", words(m.omission) || "Measured",
  ]);
  methods.append(table(["Metric", "Definition", "Measured / eligible", "Provenance", "Coverage"], definitions));
  const cohorts = data.metrics.flatMap((item) => (item.cohorts ?? []).map((group) => [
    item.title, words(group.provenance), words(group.environment), words(group.deployment),
    group.value, `${group.measured} / ${group.eligible}`,
  ]));
  if (cohorts.length) {
    methods.append(node("h3", "Resource measurements by cohort"),
      table(["Metric", "Provenance", "Runtime", "Deployment", "Value", "Measured / eligible"], cohorts));
  }
  quality.append(methods);
  $("results").append(quality);
}

function taskDetail(entry) {
  const root = panel(entry.title);
  const back = node("button", "Back to tasks", "outline");
  back.type = "button";
  back.addEventListener("click", () => {
    state.target = null;
    fetchView(true);
  });
  root.append(back, facts([
    ["Project", entry.project], ["Contract pin", entry.contract], ["Evidence freshness", entry.evidence_freshness],
    ["Review ready", entry.review_ready], ["Human accepted", entry.human_accepted], ["Resume ready", entry.resume_ready],
  ]));
  const timeline = panel("Task timeline");
  const ordered = entry.timeline.map((event) => [event.time.at ?? `Recorded ${event.recorded_at}`, words(event.kind),
    words(event.provenance), node("span", event.sha256, "pin")]);
  timeline.append(ordered.length ? table(["Time (UTC)", "Event", "Provenance", "Event pin"], ordered)
    : node("p", "No linked events in this selection.", "empty"));
  const evidence = panel("Evidence and source pins");
  for (const item of [...entry.evidence, ...entry.timeline.filter((event) => event.evidence.length).map((event) =>
    ({ kind: "event_evidence", sha256: event.sha256, value: event.evidence }))]) {
    const details = node("details");
    details.append(node("summary", `${words(item.kind)} · ${item.sha256.slice(0, 12)}`),
      node("pre", visible(item.value)));
    evidence.append(details);
  }
  if (evidence.children.length === 1) evidence.append(node("p", "No evidence matches these filters.", "empty"));
  $("records").append(root, timeline, evidence);
}

function recordTable(data) {
  const target = $("records");
  if (state.target && data.rows.length) {
    taskDetail(data.rows[0]);
    return;
  }
  if (!data.rows.length) {
    target.append(node("p", "No records match this selection.", "empty"));
    return;
  }
  const root = panel(pages[state.view][0]);
  const lists = {
    projects: [["Project UUID", "Events", "Evidence and metadata"], (item) => [item.id, item.events, item.facts]],
    skills: [["Skill", "Invoked", "Loaded", "Inferred"], (item) =>
      [item.title, item.skill_invoked || 0, item.skill_loaded || 0, item.skill_use_inferred || 0]],
    experiments: [["Experiment", "Observations"], (item) => [item.title, item.events]],
    privacy: [["Provenance", "Events"], (item) => [item.title, item.count]],
    tasks: [["Task ID", "Events", "Evidence", "Review ready", "Accepted"], (item) => {
      const button = node("button", item.title, "table-button");
      button.type = "button";
      button.addEventListener("click", () => {
        state.target = item.id;
        fetchView(true);
      });
      return [button, item.events, item.facts, item.review_ready, item.human_accepted];
    }],
  };
  if (state.view === "opportunities") {
    for (const item of data.rows) {
      const details = node("details");
      details.append(node("summary", item.title), facts([
        ["Disposition", item.disposition], ["Comparable observations", item.eligible], ["Supporting observations", item.supporting],
        ["Missing measurements", item.missing], ["Hypothesis", item.hypothesis], ["Alternative", item.alternatives.join("; ")],
        ["Validation plan", item.validation_plan], ["Expected benefit", item.expected_benefit],
        ["Expected cost", item.expected_cost], ["Invariants", item.invariants.join(" ")],
      ]));
      root.append(details);
    }
  } else {
    const [headers, project] = lists[state.view];
    root.append(table(headers, data.rows.map(project)));
  }
  target.append(root);
}

function render(data) {
  $("dataset").textContent = data.dataset === "synthetic" ? "Synthetic archive" : "Controlled archive";
  const project = $("project");
  if (project.options.length === 1) {
    data.projects.forEach((id) => {
      const option = node("option", id);
      option.value = id;
      project.append(option);
    });
  }
  $("results").replaceChildren();
  $("records").replaceChildren();
  $("search").hidden = state.view === "overview" || Boolean(state.target);
  if (state.view === "overview") overview(data);
  else {
    if (state.view === "privacy") {
      const section = panel("Access and retention");
      section.append(node("p", "This session is read-only. The operator manages consent, retention, exports and deletion through the local CLI."));
      $("results").append(section);
    }
    recordTable(data);
  }
  $("pagination").hidden = state.view === "overview" || Boolean(state.target) || data.total <= limit;
  $("previous").disabled = state.offset === 0;
  $("next").disabled = state.offset + limit >= data.total;
  $("page-count").textContent = `${Math.min(data.total, state.offset + 1)}–${Math.min(data.total, state.offset + limit)} of ${data.total}`;
}

async function fetchView(focus = false) {
  state.request?.abort();
  const request = new AbortController();
  state.request = request;
  $("status").textContent = "Loading observations…";
  $("results").setAttribute("aria-busy", "true");
  let [title, eyebrow, subtitle] = pages[state.view];
  if (state.target) title = "Task details";
  $("title").textContent = title;
  $("eyebrow").textContent = eyebrow.toUpperCase();
  $("subtitle").textContent = subtitle;
  if (focus) $("content").focus();
  const params = new URLSearchParams({ ...state.filters, view: state.view, offset: state.target ? 0 : state.offset, limit });
  if (state.target) params.set("target", state.target);
  else if (state.search) params.set("search", state.search);
  try {
    const response = await fetch(`api?${params}`, { signal: request.signal, cache: "no-store", credentials: "same-origin" });
    if (request.signal.aborted) return;
    if (response.status === 401) {
      window.location.assign(".");
      return;
    }
    if (!response.ok) throw new Error("query unavailable");
    const data = await response.json();
    if (request.signal.aborted) return;
    render(data);
    const counted = state.view === "overview" ? "event families" : "matching records";
    $("status").textContent = data.total ? `${data.total} ${counted}` : "No records match the current filters.";
  } catch (error) {
    if (error.name === "AbortError") return;
    $("results").replaceChildren();
    $("records").replaceChildren();
    $("search").hidden = true;
    $("pagination").hidden = true;
    $("status").textContent = "Observations could not be loaded. Check the filters and refresh.";
  } finally {
    if (state.request === request) $("results").setAttribute("aria-busy", "false");
  }
}

document.querySelectorAll("[data-view]").forEach((button) => button.addEventListener("click", () => {
  document.querySelector("[aria-current='page']")?.removeAttribute("aria-current");
  button.setAttribute("aria-current", "page");
  Object.assign(state, { view: button.dataset.view, search: "", offset: 0, target: null });
  $("search-value").value = "";
  fetchView(true);
}));
$("filters").addEventListener("submit", (event) => {
  event.preventDefault();
  state.filters = Object.fromEntries([...new FormData(event.currentTarget)]
    .filter(([, value]) => value.trim())
    .map(([key, value]) => [key, ["start", "end"].includes(key) ? `${value}T00:00:00Z` : value.trim()]));
  Object.assign(state, { offset: 0, target: null });
  fetchView();
});
$("clear").addEventListener("click", () => {
  $("filters").reset();
  Object.assign(state, { filters: {}, offset: 0, target: null });
  fetchView();
});
$("search").addEventListener("submit", (event) => {
  event.preventDefault();
  Object.assign(state, { search: $("search-value").value.trim(), offset: 0 });
  fetchView();
});
$("previous").addEventListener("click", () => { state.offset = Math.max(0, state.offset - limit); fetchView(); });
$("next").addEventListener("click", () => { state.offset += limit; fetchView(); });
$("refresh").addEventListener("click", () => fetchView());
function setTheme(dark) {
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  $("theme").setAttribute("aria-pressed", String(dark));
  $("theme").textContent = dark ? "Light theme" : "Dark theme";
}
$("theme").addEventListener("click", () => setTheme(document.documentElement.dataset.theme !== "dark"));
setTheme(window.matchMedia("(prefers-color-scheme: dark)").matches);
fetchView();
