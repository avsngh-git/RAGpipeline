import { api } from "./api.js";
import { fmtDuration, fmtInt, h, pill } from "./dom.js";
import { onLeave } from "./router.js";
import { failureLine } from "./run-record.js";
import { stepName } from "./steps.js";

const PERIODS = [[1, "24 hours"], [7, "7 days"], [30, "30 days"]];
const STATUS_REFRESH_MS = 10000;
const NEARLY_FULL = 0.9;
const MODES = { quick: "Quick", deep_research: "Deep research" };

function gigabytes(bytes) {
  return (bytes / 1024 ** 3).toFixed(1);
}

function message(problem, fallback) {
  return problem instanceof Error ? problem.message : fallback;
}

function memoryMeter(label, memory) {
  const amount = `${gigabytes(memory.used_bytes)} of ${gigabytes(memory.total_bytes)} GB`;
  return h("div", { class: "meter wide" },
    h("span", { text: label }),
    h("meter", { min: "0", max: String(memory.total_bytes), value: String(memory.used_bytes), "aria-label": `${label}: ${amount}` }),
    h("span", { class: "num", text: amount }));
}

function modelLine(models) {
  if (models === null) return "Ollama did not say which models are loaded.";
  if (!models.length) return "No language model is loaded. The next run loads one, which takes a moment.";
  return `Loaded now: ${models.map((model) => {
    const onGpu = model.total_bytes ? Math.round((model.gpu_bytes / model.total_bytes) * 100) : 0;
    return `${model.name} (${gigabytes(model.total_bytes)} GB, ${onGpu}% on the GPU)`;
  }).join(", ")}.`;
}

function importLine(status) {
  const { imports_waiting: waiting, imports_running: running } = status;
  if (waiting === null) return null;
  if (!waiting && !running) return h("p", { class: "muted", text: "No papers are being imported." });
  if (waiting && !running) {
    return h("p", { class: "notice", text: `${waiting} import ${waiting === 1 ? "request is" : "requests are"} waiting and none is being worked on. If this stays so, the import worker is not running.` });
  }
  return h("p", { text: `${running} import ${running === 1 ? "request" : "requests"} in progress, ${waiting} waiting.` });
}

function renderStatus(status) {
  const parts = [["Database", status.database], ["Search index", status.search_index],
    ["Search models", status.search_models], ["Language models", status.language_models]];
  const memory = status.system_memory;
  // The GPU is often almost full during a run, by design, so only its meter shows that.
  const full = memory && memory.used_bytes / memory.total_bytes >= NEARLY_FULL;
  return [
    h("div", { class: "row" }, parts.map(([name, works]) => pill(`${name}: ${works ? "working" : "not available"}`, works ? "ok" : "bad"))),
    status.language_models ? null : h("p", { class: "notice", text: "Ollama does not answer or a model is missing, so new runs cannot start. Search and saved runs still work." }),
    full ? h("p", { class: "notice", text: "The computer's memory is almost full. Runs can become slow or fail." }) : null,
    memory ? memoryMeter("Memory", memory) : null,
    status.gpu_memory ? memoryMeter("GPU memory", status.gpu_memory) : null,
    status.app_memory_bytes ? h("p", { class: "muted", text: `This app uses ${gigabytes(status.app_memory_bytes)} GB of the memory.` }) : null,
    h("p", { class: "muted", text: modelLine(status.loaded_models) }),
    importLine(status),
  ];
}

function tile(label, value, note) {
  return h("div", { class: "card tile" }, h("span", { class: "muted", text: label }),
    h("strong", { class: "tile-value", text: value }), note ? h("span", { class: "muted", text: note }) : null);
}

function runTiles(modes) {
  const sum = (key) => modes.reduce((total, mode) => total + mode[key], 0);
  const notes = [[sum("cancelled"), "cancelled"], [sum("without_answer"), "found too little evidence"]]
    .filter(([count]) => count).map(([count, text]) => `${count} ${text}`).join(", ");
  return h("div", { class: "tiles" },
    tile("Runs", fmtInt(sum("runs")), notes),
    tile("Failed", fmtInt(sum("failed"))),
    modes.filter((mode) => mode.median_seconds !== null).map((mode) => tile(`${MODES[mode.mode]}, typical time`,
      fmtDuration(mode.median_seconds * 1000), `slowest ${fmtDuration(mode.slowest_seconds * 1000)}`)));
}

function stepTable(steps) {
  const longest = Math.max(...steps.map((step) => step.total_seconds)) || 1;
  return h("div", { class: "tablewrap" }, h("table", { class: "data bars totals" },
    h("thead", null, h("tr", null,
      h("th", { scope: "col", text: "Step" }), h("th", { scope: "col", text: "Total time" }),
      h("th", { scope: "col", class: "num", text: "Total" }), h("th", { scope: "col", class: "num", text: "Times" }),
      h("th", { scope: "col", class: "num", text: "Typical" }), h("th", { scope: "col", class: "num", text: "Slowest" }))),
    h("tbody", null, steps.map((step) => h("tr", null,
      h("th", { scope: "row" }, stepName(step.source, step.name),
        step.failed ? h("span", { class: "fail-note", text: ` ${step.failed} failed` }) : null),
      h("td", null, h("div", { class: "bar-track", "aria-hidden": "true" },
        h("div", { class: "bar", style: `width:${Math.max(0.5, (step.total_seconds / longest) * 100).toFixed(2)}%` }))),
      h("td", { class: "num", text: fmtDuration(step.total_seconds * 1000) }),
      h("td", { class: "num", text: fmtInt(step.calls) }),
      h("td", { class: "num", text: fmtDuration(step.median_seconds * 1000) }),
      h("td", { class: "num", text: fmtDuration(step.slowest_seconds * 1000) }))))));
}

function runList(runs, describe) {
  return h("ul", { class: "notes" }, runs.map((run) => h("li", null,
    h("a", { href: `#/runs/${run.run_id}`, text: run.question }),
    h("p", { class: "crumbs", text: `${MODES[run.mode]} · ${new Date(run.created_at).toLocaleString()} · ${describe(run)}` }))));
}

function renderPeriod(activity) {
  if (!activity.modes.length) {
    return [h("p", { class: "muted" }, "No runs in this period. ", h("a", { href: "#/new", text: "Start one" }))];
  }
  return [
    runTiles(activity.modes),
    activity.failed_runs.length ? h("section", null, h("h3", { text: "Latest failed runs" }),
      runList(activity.failed_runs, (run) => failureLine(run.failure_category))) : null,
    activity.steps.length ? h("section", null, h("h3", { text: "Where the time goes" }), stepTable(activity.steps)) : null,
    activity.slowest_runs.length ? h("section", null, h("h3", { text: "Slowest finished runs" }),
      runList(activity.slowest_runs, (run) => `${fmtDuration(Date.parse(run.completed_at) - Date.parse(run.created_at))} from question to answer`)) : null,
  ];
}

export function renderActivity(main) {
  let active = true;
  let timer = null;
  let days = 7;
  onLeave(() => {
    active = false;
    if (timer !== null) window.clearTimeout(timer);
  });
  const now = h("div", { class: "stack" }, h("p", { class: "muted", text: "Checking…" }));
  const period = h("div", { class: "stack period", "aria-live": "polite" });
  const buttons = PERIODS.map(([value, label]) => h("button", {
    type: "button", text: label, "aria-pressed": String(value === days),
    onclick: () => {
      days = value;
      buttons.forEach((button, index) => button.setAttribute("aria-pressed", String(PERIODS[index][0] === days)));
      void loadPeriod();
    },
  }));

  async function loadStatus() {
    if (!document.hidden) {
      try {
        const status = await api("GET", "/v1/status");
        if (!active) return;
        now.replaceChildren(...renderStatus(status).flat().filter(Boolean));
      } catch (problem) {
        if (!active) return;
        now.replaceChildren(h("p", { class: "notice", text: message(problem, "Could not read the status.") }));
      }
    }
    timer = window.setTimeout(() => void loadStatus(), STATUS_REFRESH_MS);
  }

  async function loadPeriod() {
    const asked = days;
    period.replaceChildren(h("p", { class: "muted", text: "Loading runs…" }));
    try {
      const activity = await api("GET", `/v1/activity?days=${asked}`);
      if (active && asked === days) period.replaceChildren(...renderPeriod(activity).filter(Boolean));
    } catch (problem) {
      if (active && asked === days) period.replaceChildren(h("p", { class: "notice", text: message(problem, "Could not load the runs.") }));
    }
  }

  main.append(h("div", { class: "doc" }, h("h1", { text: "Activity" })),
    h("section", null, h("h2", { text: "Right now" }), now),
    h("section", null, h("h2", { text: "Your runs" }),
      h("div", { class: "seg", role: "group", "aria-label": "Period" }, buttons), period));
  void loadStatus();
  void loadPeriod();
}
