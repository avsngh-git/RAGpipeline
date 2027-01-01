// One name for each recorded step, shared by the run page and the Activity page.
const MODEL_STEPS = {
  plan: "Planned the next searches",
  evaluate: "Judged whether the evidence was enough",
  select: "Read one passage",
  synthesize: "Wrote the answer",
  judge: "Chose papers to import",
  probe: "Checked the model",
};
const TOOL_STEPS = {
  search_papers: "Searched for papers",
  search_evidence: "Searched for passages",
  get_paper: "Read a paper's details",
  get_citations: "Looked up citing papers",
  get_references: "Looked up references",
  find_related_papers: "Looked up related papers",
  discover_papers: "Searched online for papers",
  discover_by_keywords: "Searched online by keywords",
  choose_papers: "Recorded the chosen papers",
  request_ingestion: "Asked to import papers",
  ingestion_wait: "Waited for imports",
};

export function stepName(source, name) {
  const known = source === "model" ? MODEL_STEPS : TOOL_STEPS;
  if (Object.hasOwn(known, name)) return known[name];
  return source === "model" ? `Model call · ${name}` : name.replaceAll("_", " ");
}
