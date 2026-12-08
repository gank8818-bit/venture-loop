"use strict";

(() => {
  const POLL_MS = 4000;
  const TIMEOUT_MS = 6000;
  const FALLBACK_ZONE = "Asia/Shanghai";
  const ALL_DAYS = "all";
  const tags = {
    queued: ["Queued", "neutral"], running: ["Running", "running"],
    succeeded: ["Succeeded", "good"], held: ["Held", "danger"],
    awaiting_review: ["Awaiting review", "warning"], posted: ["Posted", "good"],
    skipped: ["Skipped", "neutral"],
  };

  const byId = (id) => document.getElementById(id);
  const ui = Object.fromEntries(Array.from(document.querySelectorAll("[id]"), (el) => [el.id, el]));
  const laneButtons = Array.from(ui.lanes.querySelectorAll("button"));
  const laneLabels = new Map(laneButtons.map((button) => [button.dataset.lane, button.querySelector(".lane-label").textContent]));
  const selectStamps = new WeakMap();
  let workflowStamp;
  let timelineStamp;
  let snapshot = null;
  let statusFailed = false;
  let pinnedScope = null;
  let selection = null;
  let detail = { id: null, phase: "idle", value: null };
  let statusRequest = null;
  let detailRequest = null;
  let pollTimer;

  const label = (value, fallback = "—") => typeof value === "string" && value ? value : fallback;
  const key = (value) => value == null ? "" : String(value);
  const ordinal = (value) => String(value).padStart(2, "0");
  const humanize = (value) => value.replace(/[_-]/g, " ").replace(/^./, (first) => first.toUpperCase());
  const tag = (status) => Object.hasOwn(tags, status) ? tags[status] : ["Not reported", "neutral"];
  const isRecord = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
  const plural = (count, noun) => `${count} ${noun}${count === 1 ? "" : "s"}`;
  const setText = (el, value) => { if (el.textContent !== value) el.textContent = value; };
  const statusText = (el, text, tone) => {
    setText(el, text);
    if (el.dataset.tone !== tone) el.dataset.tone = tone;
  };

  function element(type, className, content) {
    const el = document.createElement(type);
    if (className) el.className = className;
    if (content !== undefined) el.textContent = content;
    return el;
  }

  function setOptions(el, options, value, disabled) {
    const stamp = JSON.stringify(options);
    if (selectStamps.get(el) !== stamp) {
      el.replaceChildren(...options.map(([id, name]) => {
        const option = element("option", "", name);
        option.value = id;
        return option;
      }));
      selectStamps.set(el, stamp);
    }
    if (el.value !== value) el.value = value;
    if (el.disabled !== disabled) el.disabled = disabled;
  }

  let clockZone;
  let clock;
  function setZone(zone) {
    if (zone === clockZone) return;
    const options = { timeZone: zone, year: "numeric", month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" };
    try {
      clock = new Intl.DateTimeFormat("en-GB", options);
      clockZone = zone;
    } catch {
      clock = new Intl.DateTimeFormat("en-GB", { ...options, timeZone: FALLBACK_ZONE });
      clockZone = FALLBACK_ZONE;
    }
  }

  const dateOnly = new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", day: "2-digit", month: "short", year: "numeric" });
  const asEpoch = (value) => Date.parse(value) || 0;
  const exactDay = (value) => typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value) ? value : "";
  const showDate = (value) => exactDay(value) && Number.isFinite(Date.parse(value)) ? dateOnly.format(new Date(value)) : "";
  const updated = (run) => run.updated_at || run.ended_at || run.started_at;
  const runTime = (run) => asEpoch(run.started_at || updated(run) || run.date);
  const sameDay = (run, day) => day === ALL_DAYS || key(run.day) === day;
  const dateRank = (a, b) => asEpoch(b.date) - asEpoch(a.date) || runTime(b) - runTime(a) || key(a.id).localeCompare(key(b.id));
  const nodeName = (node) => label(node?.label, key(node?.id) || "Unnamed node");
  const nodesOf = (lane) => Array.isArray(lane?.nodes) ? lane.nodes : [];

  function setTime(el, value) {
    const epoch = Date.parse(value);
    if (Number.isFinite(epoch)) {
      setText(el, clock.format(epoch));
      if (el.dateTime !== value) el.dateTime = value;
    } else {
      setText(el, "—");
      el.removeAttribute("datetime");
    }
  }

  function campaignName(campaign) {
    return label(campaign.name, label(campaign.slug, key(campaign.id) || "Untitled campaign"));
  }

  function dayLabel(day) {
    if (day === ALL_DAYS) return "All days";
    if (Number(day) === 0) return "Before Day 01";
    return `Day ${ordinal(day)}`;
  }

  function campaignDayDate(start, day) {
    const date = new Date(exactDay(start));
    if (!Number.isFinite(date.getTime())) return "";
    date.setUTCDate(date.getUTCDate() + day - 1);
    return dateOnly.format(date);
  }

  function daysFor(campaign, runs) {
    const dates = new Map();
    const duration = Math.min(Number(campaign?.days) || 0, 366);
    for (let i = 1; i <= duration; i += 1) dates.set(i, campaignDayDate(campaign.start, i));
    for (const run of runs) {
      if (Number.isInteger(run.day) && !dates.has(run.day)) dates.set(run.day, showDate(run.date));
    }
    return [[ALL_DAYS, "All days"], ...Array.from(dates).sort(([a], [b]) => a - b).map(([day, date]) => {
      const id = String(day);
      return [id, date ? `${dayLabel(id)} · ${date}` : dayLabel(id)];
    })];
  }

  function autoScope(campaigns, runs) {
    const running = runs.filter((run) => run.status === "running");
    running.sort((a, b) => runTime(b) - runTime(a) || dateRank(a, b));
    const run = running[0] || runs.find((candidate) => candidate.lane === "creation") || runs[0];
    if (run) return { campaign: key(run.campaign_id), day: key(run.day) || ALL_DAYS, lane: run.lane, runId: key(run.id) };
    return { campaign: key(campaigns[0]?.id), day: ALL_DAYS, lane: "creation", runId: "" };
  }

  function resolveSelection() {
    const campaigns = [...snapshot.campaigns].sort((a, b) => asEpoch(b.start) - asEpoch(a.start) || key(a.id).localeCompare(key(b.id)));
    const runs = snapshot.runs.filter((run) => laneLabels.has(run.lane)).sort(dateRank);
    const scope = pinnedScope || autoScope(campaigns, runs);
    const campaign = campaigns.find((entry) => key(entry.id) === scope.campaign);
    const campaignRuns = runs.filter((run) => key(run.campaign_id) === scope.campaign);
    const scopedRuns = campaignRuns.filter((run) => sameDay(run, scope.day));
    const laneRuns = scopedRuns.filter((run) => run.lane === scope.lane);
    const run = scope.runId ? laneRuns.find((entry) => key(entry.id) === scope.runId) : laneRuns[0];
    if (pinnedScope && run && !pinnedScope.runId) pinnedScope.runId = key(run.id);
    return { scope, campaigns, campaign, campaignRuns, scopedRuns, laneRuns, run };
  }

  function setScope(changes) {
    if (!selection) return;
    pinnedScope = { ...selection.scope, runId: "", ...changes };
    render();
  }

  function laneView(id) {
    const lanes = snapshot?.graph?.lanes;
    return lanes && Object.hasOwn(lanes, id) ? lanes[id] : null;
  }

  function renderScope(view, visibleRun) {
    const { scope, campaigns, campaign, campaignRuns, scopedRuns, laneRuns, run } = view;
    const campaignOptions = campaigns.map((entry) => [key(entry.id), campaignName(entry)]);
    if (scope.campaign && !campaign) campaignOptions.unshift([scope.campaign, "Selected campaign · not listed"]);
    if (campaignOptions.length === 0) campaignOptions.push(["", "No campaigns yet"]);
    setOptions(ui.campaign, campaignOptions, scope.campaign, campaigns.length === 0);

    const dayOptions = daysFor(campaign, campaignRuns);
    if (!dayOptions.some(([id]) => id === scope.day)) dayOptions.push([scope.day, dayLabel(scope.day)]);
    setOptions(ui.day, dayOptions, scope.day, dayOptions.length === 1);

    const runOptions = laneRuns.map((entry) => {
      const status = visibleRun && key(visibleRun.id) === key(entry.id) ? visibleRun.status : entry.status;
      return [key(entry.id), [showDate(entry.date) || dayLabel(key(entry.day)), displayStatus(status)[0]].join(" · ")];
    });
    if (!run && scope.runId) runOptions.unshift([scope.runId, "Selected run · not listed"]);
    if (runOptions.length === 0) runOptions.push(["", "No runs in scope"]);
    setOptions(ui["run-select"], runOptions, key(run?.id) || scope.runId, runOptions.length < 2);

    const counts = new Map();
    for (const candidate of scopedRuns) counts.set(candidate.lane, (counts.get(candidate.lane) || 0) + 1);
    for (const button of laneButtons) {
      const id = button.dataset.lane;
      const count = counts.get(id) || 0;
      const name = label(laneView(id)?.label, laneLabels.get(id));
      const countEl = button.querySelector(".lane-count");
      button.disabled = false;
      button.setAttribute("aria-pressed", String(scope.lane === id));
      button.setAttribute("aria-label", `${name}, ${plural(count, "run")}`);
      setText(button.querySelector(".lane-label"), name);
      setText(countEl, String(count));
      countEl.hidden = false;
    }
    ui.follow.disabled = false;
    ui.follow.setAttribute("aria-pressed", String(!pinnedScope));
    const followNote = pinnedScope
      ? "Manual scope · kept during polling."
      : "Automatic scope · newest running, then latest Creation.";
    setText(ui["scope-note"], `${followNote} ${plural(laneRuns.length, "run")} in this lane and day scope.`);
  }

  function renderSignals() {
    const mode = snapshot?.mode;
    const stop = snapshot?.stop;
    statusText(ui.mode, mode === "fixture" ? "Fixture · simulated" : mode === "configured" ? (snapshot.delivery === "private" ? "Private rehearsal" : "Configured") : "Not reported", mode === "fixture" || snapshot?.delivery === "private" ? "warning" : "neutral");
    statusText(ui.gate, stop === true ? "Stop flag set" : stop === false ? "Stop flag clear" : "Not reported", stop === true ? "danger" : stop === false ? "good" : "neutral");
    setZone(label(snapshot?.timezone, FALLBACK_ZONE));
    setText(ui["clock-zone"], clockZone);
    setTime(ui["as-of"], snapshot?.as_of);
    const warning = ui["connection-warning"];
    warning.hidden = !statusFailed;
    if (statusFailed) {
      setText(warning, snapshot
        ? "The latest status request failed. Showing the last good snapshot; retrying automatically."
        : "The runner's status endpoint did not respond. The dashboard will retry. You can also use Refresh.");
    }
    statusText(ui.connection, statusFailed ? (snapshot ? "Snapshot stale" : "Status unavailable") : snapshot ? "Polling · 4 s" : "Connecting", statusFailed ? (snapshot ? "warning" : "danger") : snapshot ? "good" : "neutral");
    setText(ui["schedule-note"], `${clockZone} · Rules, not an execution guarantee.`);
    for (const name of ["shortlist", "shortlist_cutoff", "brief", "creation", "video_not_before"]) {
      setText(byId(`schedule-${name}`), label(snapshot?.schedule?.[name]));
    }
    setText(ui["workflow-hash"], label(snapshot?.workflow_hash));
  }

  function displayStatus(status) {
    if (status === "posted" && snapshot.mode === "fixture") return ["Simulated post", "warning"];
    if (status === "posted" && snapshot.mode !== "configured") return ["Posted · mode unknown", "warning"];
    return tag(status);
  }

  function renderRun(view, run, lane) {
    const current = run?.current_node;
    const currentName = current ? nodeName(nodesOf(lane).find((node) => node.id === current) || { id: current }) : "";
    const laneLabel = label(lane?.label, laneLabels.get(view.scope.lane));
    setText(ui["run-kicker"], `${laneLabel} / Selected run`);
    ui["run-readout"].hidden = !run;
    let publication = "";
    let blocker = "";
    if (!run) {
      setText(ui["run-title"], view.scope.runId ? "Run not in snapshot" : "No run in scope");
      setText(ui["run-subtitle"], view.scope.runId
        ? "Selection kept. Choose another scope or wait for the run to reappear."
        : view.campaigns.length ? "Try another campaign day or lane. You can still inspect this workflow below." : "No campaigns are recorded yet. You can still inspect the workflow below.");
      statusText(ui["run-state"], "No run selected", "neutral");
    } else {
      const day = dayLabel(key(run.day) || view.scope.day);
      const theme = label(run.theme, "");
      const title = theme ? `${day} · ${theme}` : `${day} · ${laneLabel}`;
      setText(ui["run-title"], title);
      setText(ui["run-subtitle"], [view.campaign && campaignName(view.campaign), showDate(run.date)].filter(Boolean).join(" / ") || "Campaign run");
      statusText(ui["run-state"], ...displayStatus(run.status));
      setText(ui["node-heading"], run.status === "held" ? "Held at node" : run.status === "queued" ? "Next node" : "Current node");
      setText(ui["current-node"], currentName || "No active node");
      setTime(ui["run-updated"], updated(run));
      const held = run.status === "held";
      const review = run.status === "awaiting_review";
      const reason = label(run.reason, held ? "No hold reason recorded." : review ? "Waiting for review. No upload is confirmed." : "");
      ui["run-reason"].hidden = !reason;
      setText(ui["reason-title"], held ? "Hold reason" : review ? "Review reason" : "Runner note");
      setText(ui["reason-text"], reason);
      if (held || review) blocker = reason;
      if (review) publication = "Review only · not uploaded";
      else if (held) publication = "Held · no upload confirmed";
      else if (run.status === "posted") {
        publication = snapshot.mode === "fixture" ? "Fixture record · not uploaded"
          : snapshot.mode === "configured" ? "Runner recorded an actual post" : "Actual upload not verified in this mode";
      } else if (run.lane === "video") publication = "No upload confirmed";
    }
    ui["upload-note"].hidden = !publication;
    setText(ui["upload-note"], publication);
    const announcement = run
      ? [laneLabel, ui["run-title"].textContent, ui["run-state"].textContent, currentName, blocker, publication].filter(Boolean).join(". ")
      : `${laneLabel}. ${ui["run-title"].textContent}.`;
    setText(ui["run-announcement"], announcement);
  }

  function transition(choice, destination, position, catalog) {
    const target = catalog.get(destination);
    const terminal = destination.startsWith("@");
    const back = target && target.index <= position;
    const edge = element("li", "edge");
    edge.dataset.route = terminal ? "terminal" : back ? "back" : "forward";
    const relation = terminal ? "Outcome" : back ? "Back to" : "Next";
    const terminalStatus = destination.slice(1);
    const terminalName = displayStatus(terminalStatus)[0];
    const name = terminal ? (terminalName === "Not reported" ? destination : terminalName)
      : target ? `${ordinal(target.index + 1)} · ${nodeName(target.node)}` : `${destination} (not in map)`;
    edge.append(element("b", "", choice ? `${choice} → ${relation}` : relation), element("span", "", name));
    return edge;
  }

  function renderWorkflow(run, lane, attempts) {
    const nodes = nodesOf(lane);
    const note = nodes.length === 0 ? "No workflow definition is available for this lane."
      : !run ? "Definition only. There are no run states to display in this scope."
      : detail.phase === "stale" ? "Last retrieved attempts shown. Follow the labelled destinations for branch and return paths."
      : detail.phase !== "ready" ? "Current node from status. Attempt states appear when run detail is available."
      : "Read in declaration order. Next, outcome and branch labels show where execution can go.";
    setText(ui["workflow-note"], note);
    setText(ui["step-count"], plural(nodes.length, "step"));
    const active = run?.current_node || null;
    const stamp = JSON.stringify([lane, attempts, active, run?.status, detail.phase, snapshot.mode]);
    if (stamp === workflowStamp) return;
    workflowStamp = stamp;
    const catalog = new Map(nodes.map((node, index) => [node.id, { node, index }]));
    const history = new Map();
    for (const attempt of attempts) {
      const entry = history.get(attempt.node);
      if (!entry) history.set(attempt.node, { latest: attempt, count: 1 });
      else {
        entry.count += 1;
        if (Number(attempt.attempt) >= Number(entry.latest.attempt)) entry.latest = attempt;
      }
    }
    const list = document.createDocumentFragment();
    for (const [index, node] of nodes.entries()) {
      const entry = history.get(node.id);
      const latest = entry?.latest;
      const current = active === node.id;
      const step = element("li", "step");
      if (current) step.setAttribute("aria-current", "step");
      const number = element("span", "step-index", ordinal(index + 1));
      number.setAttribute("aria-hidden", "true");
      const body = element("div", "step-body");
      const main = element("div", "step-main");
      const heading = element("div");
      const extras = [node.id === lane.start && "Entry", label(node.kind, ""), node.action === "preview" && "Preview only", entry && plural(entry.count, "attempt")];
      heading.append(element("p", "step-meta", extras.filter(Boolean).join(" · ")), element("h3", "", nodeName(node)));
      const state = current ? displayStatus(run.status) : latest ? displayStatus(latest.status) : [run && detail.phase !== "ready" ? "No detail" : "Not visited", "neutral"];
      const where = current ? (run.status === "queued" ? "Next · " : "Current · ") : "";
      const pill = element("span", "pill", `${where}${state[0]}`);
      pill.dataset.tone = state[1];
      main.append(heading, pill);
      body.append(main);
      const summary = label(latest?.reason, label(latest?.summary, ""));
      if (summary) body.append(element("p", "step-note", summary));
      const edges = element("ul", "edges");
      edges.setAttribute("aria-label", "Allowed transitions");
      edges.setAttribute("role", "list");
      if (typeof node.next === "string") edges.append(transition("", node.next, index, catalog));
      for (const [choice, dest] of Object.entries(node.routes || {})) {
        if (typeof dest === "string") edges.append(transition(choice, dest, index, catalog));
      }
      if (edges.childElementCount) body.append(edges);
      step.append(number, body);
      list.append(step);
    }
    ui["workflow-list"].replaceChildren(list);
  }

  function renderTimeline(run, lane, events) {
    const note = !run ? "Select a run to see its recorded events."
      : detail.phase === "loading" ? "Fetching recorded activity…"
      : detail.phase === "missing" ? "Run detail was not found. Retrying automatically."
      : detail.phase === "unavailable" ? "Run detail is unavailable. Retrying automatically."
      : detail.phase === "stale" ? "Detail refresh failed. Showing previously retrieved events."
      : events.length ? "Newest first · timestamps use the runner clock." : "No events have been recorded for this run.";
    setText(ui["timeline-note"], note);
    setText(ui["event-count"], plural(events.length, "event"));
    const stamp = JSON.stringify([events, lane, clockZone]);
    if (stamp === timelineStamp) return;
    timelineStamp = stamp;
    const nodes = new Map(nodesOf(lane).map((node) => [node.id, nodeName(node)]));
    const sorted = events.map((event, index) => ({ event, index }));
    sorted.sort((a, b) => asEpoch(b.event.at) - asEpoch(a.event.at) || b.index - a.index);
    const list = document.createDocumentFragment();
    for (const { event } of sorted) {
      const li = element("li", "event");
      const meta = element("div", "event-meta");
      const type = humanize(label(event.type, "Event"));
      const time = element("time");
      setTime(time, event.at);
      meta.append(element("span", "event-type", type), time);
      li.append(meta, element("p", "", label(event.message, "No event message recorded.")));
      if (event.node) li.append(element("span", "event-node", nodes.get(event.node) || key(event.node)));
      list.append(li);
    }
    ui["timeline-list"].replaceChildren(list);
  }

  function renderPackage(value) {
    ui.package.hidden = !value;
    if (!value) return;
    setText(ui["package-note"], detail.phase === "stale"
      ? "Previously retrieved metadata; not evidence of an upload." : "Manifest metadata only; not evidence of an upload.");
    setText(ui["package-id"], label(value.id));
    setText(ui["package-sha"], label(value.manifest_sha256));
  }

  function render(refreshDetail = false) {
    renderSignals();
    if (!snapshot) {
      if (statusFailed) {
        setText(ui["run-title"], "Status unavailable");
        setText(ui["run-subtitle"], "No runner snapshot received yet.");
        statusText(ui["run-state"], "Not connected", "neutral");
      }
      return;
    }
    selection = resolveSelection();
    const id = key(selection.run?.id) || null;
    if (id !== detail.id) {
      detailRequest?.abort();
      detailRequest = null;
      detail = { id, phase: id ? "loading" : "idle", value: null };
      refreshDetail = true;
    }
    const value = detail.value;
    // A changed workflow may differ from a run's recorded workflow. Prefer
    // the run detail's map without changing either graph or active run.
    const lane = value?.lane || laneView(selection.scope.lane);
    // Honor the status snapshot on timestamp ties (runner updates may share a second).
    const run = detail.phase === "ready" && asEpoch(updated(value.run)) > asEpoch(updated(selection.run))
      ? value.run : selection.run;
    renderScope(selection, run);
    renderRun(selection, run, lane);
    renderWorkflow(run, lane, value?.attempts || []);
    renderTimeline(run, lane, value?.events || []);
    renderPackage(value?.package);
    if (refreshDetail && id && !detailRequest) void pollDetail(id);
  }

  async function api(path, controller) {
    const timer = setTimeout(() => controller.abort(), TIMEOUT_MS);
    try {
      const response = await fetch(path, {
        signal: controller.signal, cache: "no-store", mode: "same-origin", credentials: "omit", redirect: "error",
      });
      return { status: response.status, data: response.ok ? await response.json() : null };
    } finally {
      clearTimeout(timer);
    }
  }

  async function pollDetail(id) {
    const controller = new AbortController();
    detailRequest = controller;
    let next;
    try {
      const { status, data } = await api(`/api/runs/${encodeURIComponent(id)}`, controller);
      if (status === 404) next = { id, phase: "missing", value: null };
      else {
        if (!isRecord(data?.run) || key(data.run.id) !== id || !isRecord(data.lane)
          || !Array.isArray(data.attempts) || !Array.isArray(data.events)) throw new Error("Invalid run detail");
        next = { id, phase: "ready", value: data };
      }
    } catch {
      next = { id, phase: detail.value ? "stale" : "unavailable", value: detail.value };
    }
    if (detailRequest !== controller) return; // A response for a previous selection cannot replace this one.
    detailRequest = null;
    detail = next;
    render();
  }

  async function pollStatus() {
    if (statusRequest) return;
    clearTimeout(pollTimer);
    statusRequest = new AbortController();
    ui.refresh.setAttribute("aria-disabled", "true");
    try {
      const { data } = await api("/api/status", statusRequest);
      if (data?.schema !== "venture-loop/status-v1" || !Array.isArray(data.campaigns)
        || !Array.isArray(data.runs) || !isRecord(data.graph?.lanes)) throw new Error("Invalid status snapshot");
      snapshot = data;
      statusFailed = false;
    } catch {
      statusFailed = true;
    } finally {
      statusRequest = null;
      ui.refresh.setAttribute("aria-disabled", "false");
      pollTimer = setTimeout(pollStatus, POLL_MS);
    }
    render(!statusFailed);
  }

  ui.refresh.addEventListener("click", pollStatus);
  ui.follow.addEventListener("click", () => {
    if (!selection) return;
    if (pinnedScope) {
      pinnedScope = null;
      render();
    } else setScope({ runId: key(selection.run?.id) });
  });
  ui.campaign.addEventListener("change", () => setScope({ campaign: ui.campaign.value, day: ALL_DAYS }));
  ui.day.addEventListener("change", () => setScope({ day: ui.day.value }));
  ui["run-select"].addEventListener("change", () => setScope({ runId: ui["run-select"].value }));
  for (const button of laneButtons) button.addEventListener("click", () => {
    const lane = button.dataset.lane;
    setScope(lane === selection.scope.lane ? { lane, runId: selection.scope.runId } : { lane });
  });

  void pollStatus();
})();
