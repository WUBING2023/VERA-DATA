// Editorial illustration. The threads are schematic and do not encode scores.
const canvas = document.querySelector("#threads");
const svg = (tag, attributes) => {
  const node = document.createElementNS(canvas.namespaceURI, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  canvas.append(node);
};
for (let x = 10; x < 560; x += 20) {
  for (let y = 5; y < 370; y += 20) {
    svg("circle", {cx:x, cy:y, r:0.7, fill:"#50847d"});
  }
}
const ribbons = [
  [45, 346, 165, "#65cfba"],
  [175, 14, 193, "#f8eabd"],
  [300, 185, 221, "#ff906e"]
];
for (const [start, bend, end, color] of ribbons) {
  for (let line = 0; line < 27; line++) {
    const y = start + line * 1.75;
    const z = end + line * 0.72;
    const mid = bend + (185 - bend) * line / 53;
    const d = 'M 0 '+y+' C 160 '+y+' 152 '+mid+' 282 '+mid+
              ' S 391 '+z+' 503 '+z+' H 560';
    svg("path", {d, stroke:color, fill:"none", "stroke-width":0.92, opacity:0.85});
    if (line % 6 === 0) {
      const path = canvas.lastElementChild;
      const p = path.getPointAtLength(path.getTotalLength() * (0.12 + line / 34));
      svg("circle", {cx:p.x, cy:p.y, r:3.7, fill:color, stroke:"#073532"});
    }
  }
}

const studies = {
  "MaDI-Bench": ["Fuse", "20 tasks weighted equally. The study reused upstream mappings and other intermediate data. Applying the same selector to the authors’ groups reduces the gap to 0.15 points."],
  "AutoDCWorkflow": ["Clean", "142 requests on 96 tables, including 24 zero scores. The deterministic workflow used public feedback. The reference is a published result."],
  "KGI-Bench": ["Link", "Final cumulative facts after three RDF updates to MovieKG. Both sides used three DeepSeek Flash requests. A separate text-only run scored 16.12%."],
  "LakeBench": ["Seek", "OpenData Join with 3,171 query columns, including 68 without eligible positives. The ranker used 53,160 supplied training pairs."],
  "DataAgentBench": ["Investigate", "267 of 270 trials passed. Pass@1 gives each of 12 datasets equal weight. This run used hints and public feedback. The highest listed system used a different model and a semantic layer."],
  "BIRD": ["Query", "1,054 of 1,534 passed on the exported SQL. Selection reused candidates. The highest visible Dev score with the same version label is 72.69%. No hidden Test result is available."],
  "ELT-Bench": ["Build", "ELT-Bench++ v5 local evaluation. Nexus passed 83 of 202 target tables and the reference passed 72. Both completed 22 of 100 pipelines."],
  "DataPrep-Bench": ["Curate", "Mean of nine correlations across three domains and three models. The local control uses existing features. Omitting science reduces the difference to about 0.00014."]
};

function append(parent, tag, text, className) {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  parent.append(node);
  return node;
}
const notes = {
  DataAgentBench: {
    title: "DataAgentBench", metric: "Stratified Pass@1",
    explanation: "The expanded list includes tuned entries. Our 520-request run used public feedback and is ineligible for new submissions.",
    url: "https://ucbepic.github.io/DataAgentBench/",
    control: "One Flash request per attempt. Our 211 passes and the query-tool port’s 179 use equal dataset weights. The control omits the full Phoenix agent."
  },
  BIRD: {
    title: "BIRD-SQL", metric: "Dev 20251106 EX",
    explanation: "Scores show New Dev. Test labels identify two RS entries. With mixed versions, 61 of 134 Dev values are higher.",
    url: "https://bird-bench.github.io/",
    control: "Earlier database, two Flash calls per question, shared lookup and normalization. The CHESS templates omit the full repair loop. On the frozen judge without the shared pass, the scores are 61.99% and 65.38%."
  }
};

for (const [name, row] of Object.entries(evidence.context)) {
  const note = notes[name];
  const panel = append(document.querySelector("#contexts"), "article", "");
  append(panel, "h3", note.title);
  append(panel, "p", note.metric + "  ·  selected scores", "note");
  const list = append(panel, "ul", "");
  for (const [method, score] of row.examples) {
    const own = method === "VERA-DATA";
    const li = append(list, "li", "", own ? "local" : "");
    append(li, "span", own ? method + " · local" : method);
    const track = append(li, "span", "", "track");
    append(track, "i", "").style.width = score + "%";
    append(li, "b", score.toFixed(2) + "%");
  }
  const n = row.higher + row.equal + row.lower;
  append(panel, "strong", row.higher + " of " + n + " public scores higher");
  append(panel, "div", "If inserted by score: " + (row.higher + 1) + " of " + (n+1), "position");
  append(panel, "p", note.explanation, "note");
  const anchor = append(panel, "a", "Official score list ↗", "link");
  anchor.href = note.url;
}

const results = document.querySelector("#results");
const nodes = new Map();
const header = append(results, "div", "", "row labels");
for (const title of ["Study / metric", "Operation", "Nexus", "Reference", "Gap", ""]) {
  append(header, "span", title);
}
for (const [name, row] of Object.entries(evidence.studies)) {
  const [operation, scope] = studies[name];
  const item = append(results, "details", "");
  nodes.set(name, item);
  const line = append(item, "summary", "", "row");
  const label = {"BIRD": "BIRD Dev", "ELT-Bench": "ELT-Bench++ v5"}[name] || name;
  const title = append(line, "strong", label);
  append(title, "small", row.metric);
  append(line, "span", operation, "operation");
  const suffix = row.unit === "r" ? "" : "%";
  append(line, "b", row.nexus + suffix);
  append(line, "span", row.comparator + suffix);
  const sign = Number(row.difference) > 0 ? "+" : "";
  append(line, "span", sign + row.difference + (suffix ? " pp" : ""), sign ? "gain" : "loss");
  append(line, "span", "+", "expand").setAttribute("aria-hidden", "true");
  const info = append(item, "div", "", "info");
  append(info, "p", scope);
  append(info, "p", "Reference — " + row.reference);
  append(info, "a", operation + " research adapter ↗", "link").href =
    "https://github.com/WUBING2023/VERA-DATA/blob/main/src/nexus/bench/" + operation.toLowerCase() + ".py";
}

function selectView(arm) {
  const control = arm === "control";
  for (const btn of document.querySelectorAll("[data-arm]")) {
    btn.setAttribute("aria-pressed", String(btn.dataset.arm === arm));
  }
  for (const name of Object.keys(evidence.controls)) {
    const element = nodes.get(name);
    const row = (control ? evidence.controls : evidence.studies)[name];
    const cells = element.querySelector("summary").children;
    cells[0].querySelector("small").textContent = row.metric;
    cells[2].textContent = row.nexus + "%";
    cells[3].textContent = row.comparator + "%";
    const positive = Number(row.difference) > 0;
    cells[4].textContent = (positive ? "+" : "") + row.difference + " pp";
    cells[4].className = positive ? "gain" : "loss";
    const body = element.querySelector(".info").children;
    body[0].textContent = control ? notes[name].control : studies[name][1];
    body[1].textContent = "Reference — " + row.reference;
  }
  document.querySelector("#viewnote").textContent = control
    ? "Earlier one-call DAB and two-call BIRD runs. These ports omit parts of the original agents."
    : "DataAgentBench and BIRD compare with the highest published value in each stated group.";
}
for (const btn of document.querySelectorAll("[data-arm]")) {
  btn.addEventListener("click", () => selectView(btn.dataset.arm));
}
selectView("report");

const {boroughs, by_pickup_then_dropoff: counts, trips, swapped_names_would_change: changed} = evidence.taxi;
const from = document.querySelector("#from");
const to = document.querySelector("#to");
const swap = document.querySelector("#swap");
const format = value => value.toLocaleString("en-US");
for (const select of [from, to]) {
  for (const name of boroughs) select.add(new Option(name, name));
}
from.value = "Queens";
to.value = "Manhattan";

function update() {
  const reversed = swap.getAttribute("aria-pressed") === "true";
  const a = from.selectedIndex;
  const b = to.selectedIndex;
  const pairs = [[a,b], [b,a]];
  const values = pairs.map(([i,j]) => reversed ? counts[j][i] : counts[i][j]);
  document.querySelector("#mode").textContent = reversed
    ? "Hypothetical swap  /  pickup uses DOLocationID"
    : "Recorded mapping  /  pickup uses PULocationID";
  document.querySelectorAll("#flows div").forEach((bar, i) => {
    const [origin, destination] = pairs[i];
    bar.hidden = i === 1 && a === b;
    bar.querySelector("span").textContent = boroughs[origin] + " → " + boroughs[destination];
    bar.querySelector("strong").textContent = format(values[i]) + " trips";
    bar.querySelector("i").style.width = (100 * values[i] / Math.max(...values, 1)) + "%";
  });
  const message = values[0] === values[1]
    ? "This selection has identical counts in both directions."
    : "Swapping the keys reverses the two counts.";
  document.querySelector("#explanation").textContent = message + " Across all " +
    format(trips) + " trips, " + format(changed) + " would change at least one zone name.";
}
from.onchange = to.onchange = update;
swap.onclick = () => {
  swap.setAttribute("aria-pressed", String(swap.getAttribute("aria-pressed") !== "true"));
  swap.textContent = swap.getAttribute("aria-pressed") === "true"
    ? "↶  Restore recorded roles" : "⇄  Swap field roles";
  update();
};
update();
document.querySelector("#interactive").hidden = false;

// Resolve the documentation and source links in a downloaded source archive.
if (location.protocol === "file:") {
  const prefix = "https://github.com/WUBING2023/VERA-DATA/blob/main/";
  for (const a of document.links) {
    if (a.href.startsWith(prefix)) a.href = "../" + a.href.slice(prefix.length);
  }
}
