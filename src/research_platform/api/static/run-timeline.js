import { fmtDuration, h } from "./dom.js";
import { storyEvents } from "./run-record.js";
import { stepName } from "./steps.js";

const ACTIVE = ["queued", "running", "waiting_for_ingestion"];

// A step is saved when it ends, so it started its duration earlier.
// Steps of one kind in a row share a line: a run reads dozens of passages.
function timelineRows(events) {
  const rows = [];
  for (const event of events) {
    const end = Date.parse(event.recorded_at);
    if (Number.isNaN(end)) continue;
    const source = event.event_type;
    const name = source === "model" ? event.kind : event.tool_name;
    const duration = event.duration_ms || 0;
    const failed = event.status === "failed" || event.status === "rejected" ? 1 : 0;
    const last = rows.at(-1);
    if (last && last.source === source && last.name === name) {
      last.end = Math.max(last.end, end);
      last.start = Math.min(last.start, end - duration);
      last.duration += duration;
      last.count += 1;
      last.failed += failed;
    } else {
      rows.push({ source, name, start: end - duration, end, duration, count: 1, failed });
    }
  }
  return rows;
}

// Time that no step covers. Steps can overlap, so add up only what is new.
function uncovered(rows, start, end) {
  let covered = 0;
  let reached = start;
  for (const row of [...rows].sort((left, right) => left.start - right.start)) {
    const from = Math.max(row.start, reached);
    if (row.end > from) {
      covered += row.end - from;
      reached = row.end;
    }
  }
  return Math.max(0, end - start - covered);
}

export function renderTimeline(run, record) {
  const rows = timelineRows(storyEvents(record));
  const created = Date.parse(run.created_at);
  if (!rows.length || Number.isNaN(created)) return null;
  const start = Math.min(created, ...rows.map((row) => row.start));
  const finished = Date.parse(run.completed_at);
  const end = Math.max(...rows.map((row) => row.end),
    ACTIVE.includes(run.status) ? Date.now() : Number.isNaN(finished) ? 0 : finished);
  const total = Math.max(1, end - start);
  const gap = uncovered(rows, start, end);
  const longest = rows.reduce((best, row) => (row.duration > best.duration ? row : best));
  return h("section", null, h("h2", { text: "Where the time went" }),
    h("p", { text: `${fmtDuration(total)} from the question to ${ACTIVE.includes(run.status) ? "now" : "the end"}. The longest part was “${stepName(longest.source, longest.name)}” with ${fmtDuration(longest.duration)}.` }),
    h("div", { class: "tablewrap" }, h("table", { class: "data bars" },
      h("thead", null, h("tr", null,
        h("th", { scope: "col", text: "Step" }),
        h("th", { scope: "col", text: `0 to ${fmtDuration(total)}` }),
        h("th", { scope: "col", class: "num", text: "Time" }))),
      h("tbody", null, rows.map((row) => {
        const left = Math.min(99.5, ((row.start - start) / total) * 100);
        const width = Math.min(100 - left, Math.max(0.5, ((row.end - row.start) / total) * 100));
        return h("tr", null,
          h("th", { scope: "row" }, `${stepName(row.source, row.name)}${row.count > 1 ? ` × ${row.count}` : ""}`,
            row.failed ? h("span", { class: "fail-note", text: ` ${row.failed} failed` }) : null),
          h("td", null, h("div", { class: "bar-track", "aria-hidden": "true" },
            h("div", { class: `bar${row.failed ? " bad" : ""}`, style: `margin-left:${left.toFixed(2)}%;width:${width.toFixed(2)}%`, title: `Started after ${fmtDuration(row.start - start)}, took ${fmtDuration(row.duration)}` }))),
          h("td", { class: "num", text: fmtDuration(row.duration) }));
      })))),
    gap >= 1000 ? h("p", { class: "muted", text: `${fmtDuration(gap)} had no recorded step, such as waiting for an earlier run, moving models on and off the GPU, and saving.` }) : null);
}
