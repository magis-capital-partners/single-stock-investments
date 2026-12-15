import {
  extra,
  nextSlot,
  plan,
  readClock,
  runsByWorkflow,
  state,
  splitSources,
} from "./health.js";
import { atlasPath, atlasRoute } from "./routes.js";

const D = { jobs: {}, feeds: [], r: [] };
const panel = document.getElementById("atlas-panel"),
  $ = (id) => panel.querySelector("#atlas-" + id),
  page = $("page"),
  repo = "https://github.com/magis-capital-partners/single-stock-investments/",
  base = repo + "blob/main/",
  site = location.origin + "/";
const esc = (s) =>
  String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
const link = (url, label) =>
    '<a target="_blank" rel="noopener" href="' +
    esc(url) +
    '">' +
    esc(label) +
    " ↗</a>",
  src = (p, label = p) => link(base + p, label),
  job = (k) => src(".github/workflows/" + k + ".yml", k + ".yml"),
  btn = (text, to, active = false) =>
    '<button type="button" data-go="' +
    esc(to) +
    '" aria-pressed="' +
    active +
    '">' +
    esc(text) +
    "</button>",
  tag = (s, c = "") => '<span class="tag ' + c + '">' + esc(s) + "</span>";
const opts = (arr) =>
    arr.map((x) => "<option>" + esc(x) + "</option>").join(""),
  cap = (s) => '<div class="cap">' + esc(s) + "</div>",
  heading = (title, desc) => {
    $("title").textContent = title;
    $("intro").textContent = desc;
  };
const palette = [
    "accent-blue", "accent-cyan", "warning", "accent-purple", "negative", "positive",
  ],
  paint = (i) => "--flow:var(--" + palette[i % palette.length] + ")",
  names = ["Main SSI", "Split research", "Fund letters"],
  idx = (k) => D.db.findIndex((x) => x.code === k);
const group = (k) =>
  k.startsWith("fl_")
    ? "Fund letters"
    : k.startsWith("sleeve_realized")
      ? "Realized results"
      : k.startsWith("sleeve_")
        ? "Sleeves"
        : k.startsWith("portfolio_")
          ? /order|contract/.test(k)
            ? "Requests & orders"
            : "Book & strategies"
          : k.startsWith("rs_shadow")
            ? "Shadow simulation"
            : k.startsWith("rs_announcement")
              ? "Announcement quotes"
              : k.startsWith("rs_execution") || k === "rs_borrow_observations"
                ? "Execution studies"
                : k.startsWith("rs_")
                  ? "Events & evidence"
                  : /risk|criticality|stress/.test(k)
                    ? "Market risk"
                    : /borrow|quotes/.test(k)
                      ? "Quotes & borrow"
                      : k.startsWith("research_")
                        ? "User state"
                        : /restore|migrations|ops_state/.test(k)
                          ? "Administration"
                          : "Valuation & evidence";
const overview = () => [
  [
    "Research & marks",
    "SEC · issuers · exchanges",
    "GitHub builds",
    "Prices, models, events",
    "Protected files",
    "Vault and R2 → Pages",
    "Dashboard files",
    "Charts, warrants, backtest",
    2,
  ],
  [
    "Operational data",
    "Ticker files · Flex · risk",
    "Incremental seed",
    "Or signed publisher push",
    "Main SSI D1",
    Object.keys(D.db[0].t).length + " app tables",
    "Pages APIs",
    "Valuations, risk, portfolio",
    28,
  ],
  [
    "Split research",
    "Filings · wires · quotes",
    "Lightsail watch",
    "Events and simulation",
    "Split D1 + R2",
    Object.keys(D.db[1].t).length + " app tables",
    "Worker → Pages",
    "Announcements, shadow",
    16,
  ],
  [
    "Live results",
    "NY4 local receipts",
    "Pilot reports",
    "Status and daily review",
    "Private R2",
    "RS_PILOT_EVIDENCE",
    "Pilot history API",
    "Reviewed live sessions",
    18,
  ],
  [
    "Investor letters",
    "Reports and PDFs",
    "Extract & review",
    "Revisions and ideas",
    "Fund letters D1",
    Object.keys(D.db[2].t).length + " app tables",
    "Letters API",
    "Released ideas and sources",
    10,
  ],
  [
    "Ownership",
    "13F · fund disclosures",
    "Match managers",
    "Pin dated snapshots",
    "History archive",
    "Checkpoint + public reports",
    "Pages assets",
    "Holdings and overlap",
    8,
  ],
];
function home() {
  heading(
    "How SSI reaches the dashboard",
    "Read each path from left to right. Choose a row to see its sources, schedule, stored records and publication checks.",
  );
  return (
    '<div class="panel"><div class="flow labels">' +
    ["01 · Source", "02 · Process", "03 · Storage", "04 · Delivery"]
      .map(cap)
      .join("") +
    "</div>" +
    overview()
      .map(
        (a, i) =>
          '<button class="flow lane" style="' +
          paint(i) +
          '" data-go="1/' +
          a[8] +
          '">' +
          [0, 2, 4, 6]
            .map(
              (j) =>
                '<span class="node"><b>' +
                a[j] +
                "</b><small>" +
                a[j + 1] +
                "</small></span>",
            )
            .join("") +
          "</button>",
      )
      .join("") +
    '</div><div class="tip"><b>Why dates can disagree</b> &nbsp; Pages files, database imports and producer reports publish independently. ' +
    btn("Check sources", 6) +
    '</div><div class="cols">' +
    [
      [
        "Source date",
        "Which trading session, filing or report does the record describe? A new filing can cover an older quarter.",
      ],
      [
        "Collection time",
        "When did a producer retrieve and verify the input? Scheduled jobs can run late, skip a covered session or fail.",
      ],
      [
        "Publication time",
        "When did the file, database row or report become visible? These delivery paths can finish independently.",
      ],
    ]
      .map(
        (a) =>
          '<section class="panel"><h3>' +
          a[0] +
          "</h3><p>" +
          a[1] +
          "</p></section>",
      )
      .join("") +
    "</div>"
  );
}
function refs(r) {
  return r
    .slice(11)
    .join(" ")
    .split(" ")
    .filter((x) => x.includes("/"))
    .map((p) => (p.startsWith("/") ? link(site.slice(0, -1) + p, p) : src(p)))
    .join("");
}
function trace(n) {
  const r = D.r[n],
    i = idx(r[10]),
    sections = [...new Set(D.r.map((route) => route[0]))];
  heading(
    "Trace a feed",
    "Follow one data product from its source to the dashboard. Times are configured targets. ET follows New York daylight saving time.",
  );
  return (
    '<div class="side"><aside class="stack" aria-label="Data products">' +
    sections
      .map(
        (g) =>
          cap(g) +
          D.r
            .map((a, j) => (a[0] === g ? btn(a[1], "1/" + j, j === n) : ""))
            .join(""),
      )
      .join("") +
    '</aside><section class="panel" style="' +
    paint(sections.indexOf(r[0])) +
    '"><div class="row spread"><h2>' +
    r[1] +
    "</h2>" +
    tag(r[0]) +
    "</div><p>" +
    r[6] +
    "</p>" +
    traceHealth(n) +
    '<div class="atlas-detail"><div>' +
    ["Inputs", "Processing", "Storage", "Visible in"]
      .map(
        (s, k) =>
          '<div class="step"><i>' +
          (k + 1) +
          "</i><div>" +
          cap(s) +
          "<h3>" +
          r[k + 2] +
          "</h3></div></div>",
      )
      .join("") +
    '</div><div class="links">' +
    cap("Implementation") +
    src(r[8]) +
    refs(r) +
    (r[7] === "—"
      ? ""
      : cap("Workflow definitions") +
        r[7].split(" ").map(job).join("") +
        btn("Show schedule", "2/" + r[7].split(" ")[0])) +
    '</div></div><div class="tip">' +
    r[9] +
    "</div>" +
    (i < 0
      ? ""
      : cap("Related tables") +
        '<div class="chips">' +
        r[11]
          .split(" ")
          .map((t) => btn(t, "3/" + i + "/" + t))
          .join("") +
        "</div>") +
    "</section></div>"
  );
}
const days = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"],
  dmap = {
    "*": "Daily",
    "1-5": "Mon–Fri",
    "2-6": "Tue–Sat",
    "2-5": "Tue–Fri",
    "1,2,4,5,6": "Mon Tue Thu Fri Sat",
    "0,3": "Sun Wed",
  };
const tasks = [
  "Full intake",
  "Technicals",
  "Activist scan",
  "Light downloads",
  "Full harvest",
  "Drive intake",
  "13F check",
  "12-quarter 13F review",
  "Portfolio news",
  "Buybacks",
  "Corporate actions",
  "World model",
];
const pad = (x) => String(x).padStart(2, "0");
function when([cron, z]) {
  let [m, hr, dom, mo, d] = cron.split(" "),
    day = dom === "21" ? "Feb May Aug Nov 21" : dmap[d] || days[+d],
    zone = z === "UTC" ? "UTC" : "ET";
  let t =
    m === "3-58/5"
      ? "Every 5 min from :03"
      : hr === "*"
        ? "Hourly at :11 and :41"
        : hr.startsWith("*/")
          ? "Every " + hr.slice(2) + " h at :" + pad(m)
          : hr === "13-22"
            ? "13–22h at :17 and :47"
            : hr
                .split(",")
                .map((a) => pad(a) + ":" + pad(m))
                .join(", ");
  return day + " · " + t + " " + zone;
}
const date = (s) => s.slice(0, 10) + " " + s.slice(11, 16) + " UTC";
const status = (r) =>
  r
    ? link(repo + "actions/runs/" + r[0], date(r[1])) +
      " " +
      tag(
        r[3] || r[2],
        tone(r[3] || r[2]),
      )
    : "No sample";
const tbl = (head, rows) =>
  '<div class="workspace-scroll tbl"><table><thead><tr>' +
  head.map((t) => "<th>" + t + "</th>").join("") +
  "</tr></thead><tbody>" +
  rows
    .map(
      (a) =>
        "<tr>" +
        a
          .map((v, i) => '<td data-label="' + esc(head[i]) + '">' + v + "</td>")
          .join("") +
        "</tr>",
    )
    .join("") +
  "</tbody></table>" +
  (rows.length ? "" : "<p>No matching records.</p>") +
  "</div>";
const special = [
  [
    "Lightsail collector",
    "Continuous · loop target 1 second",
    "Source-specific checks and backoff",
    "dashboard/cloudflare/reverse-split-live/deploy/lightsail/run.sh",
  ],
  [
    "Lightsail market status",
    "Every minute in session",
    "Nasdaq halts and restrictions",
    "dashboard/cloudflare/reverse-split-live/deploy/lightsail/README.md",
  ],
  [
    "Flex book",
    "Tue–Sat 07:15 ET",
    "Prior session, Friday included",
    "_system/trading/portfolio_hub/deploy/user/portfolio-hub-flex.timer",
  ],
  [
    "Allocation publication",
    "Hourly + up to 5 min jitter",
    "May reuse last Flex statement",
    "_system/trading/portfolio_hub/deploy/user/portfolio-hub-publisher.timer",
  ],
  [
    "Pilot status",
    "Mon–Fri 09:00–16:11 ET",
    "Every minute at second 40",
    "_system/trading/rs_paper_executor/rs-pilot-telemetry.timer",
  ],
  [
    "Pilot evidence",
    "Mon–Fri 09:00 ET",
    "Evidence producer timer",
    "_system/trading/rs_evidence/rs-evidence-producers.timer",
  ],
];
function controls(options, ph) {
  return (
    '<div class="control row"><select id="atlas-filter" aria-label="Category">' +
    opts(options) +
    '</select><input type="search" id="atlas-query" placeholder="' +
    ph +
    '" aria-label="' +
    ph +
    '"><span id="atlas-total" class="sub" aria-live="polite"></span></div><div id="atlas-results"></div>'
  );
}
function wire(fn, q = "", f = "") {
  if (f) $("filter").value = f;
  $("query").value = q;
  const show = () => {
    const [rows, html] = fn(
      $("filter").value,
      $("query").value.toLowerCase().trim(),
    );
    $("total").textContent = rows.length + (rows.length === 1 ? " result" : " results");
    for (const chip of panel.querySelectorAll("[data-health]")) {
      chip.setAttribute("aria-pressed", chip.dataset.health === $("filter").value);
    }
    $("results").innerHTML = html;
  };
  $("filter").onchange = $("query").oninput = show;
  show();
}
function clock(q) {
  heading(
    "Update clock",
    "Scheduled workflows plus event-driven workflows and host timers. Recent starts sample the latest 100 main-branch runs across all triggers. A missing run means no sample. A green run can skip a job.",
  );
  page.innerHTML =
    '<div class="tip">The schedule is a target. GitHub can queue jobs for hours. The Lightsail collector replaces the GitHub collector and status jobs, so skipped fallback runs can be expected. Host timer configuration does not verify service uptime.</div>' +
    controls(
      ["All triggers", "Scheduled", "Event only", "Host timers"],
      "Find a workflow, source or job",
    );
  wire((f, q) => {
    let rows = [];
    if (f === "All triggers" || f === "Host timers")
      for (let a of special)
        if (a.join(" ").toLowerCase().includes(q))
          rows.push([src(a[3], a[0]), a[1], a[2], tag("Host config", "dim")]);
    for (let [k, w] of Object.entries(D.jobs)) {
      if (
        f === "Host timers" ||
        (f === "Scheduled" && !w.slots.length) ||
        (f === "Event only" && w.slots.length)
      )
        continue;
      let slots = w.slots.map(
        (s, i) =>
          (k === "data-pipeline"
            ? "<b>" + esc(tasks[i] || "Pipeline") + "</b><br>"
            : "") +
          esc(when(s)) +
          (["reverse-split-live", "reverse-split-market-status"].includes(k)
            ? "<small>Fallback trigger</small>"
            : "<small>Next · " + fmt(nextSlot(s, Date.now())) + "</small>") +
          '<small class="mono">' +
          s[0] +
          "</small>",
      );
      if (
        ![k, w.title, ...w.jobs, ...slots, ...w.events]
          .join(" ")
          .toLowerCase()
          .includes(q)
      )
        continue;
      rows.push([
        job(k) +
          "<small>" +
          esc(w.title) +
          "</small>" +
          link(repo + "actions/workflows/" + k + ".yml", "Run history"),
        slots.join("") || "On event",
        w.events.join(" · ") +
          "<details><summary>" +
          w.jobs.length +
          " jobs</summary>" +
          w.jobs.map(esc).join(" · ") +
          "</details>",
        w.runs.map(status).join("<br>") || "No sample",
      ]);
    }
    return [
      rows,
      tbl(
        ["Producer", "Target & cron", "Trigger types", "Recent starts"],
        rows,
      ),
    ];
  }, q);
}
function databases(i, t) {
  let db = D.db[i],
    tables = db.t;
  heading(
    "Database relationships",
    "Application schema from versioned migrations. Arrows connect a referencing column to its declared parent key. Application-managed links are shown separately. Infrastructure tables are omitted.",
  );
  page.innerHTML =
    '<div class="row">' +
    D.db
      .map((d, j) =>
        btn(names[j] + " · " + Object.keys(d.t).length, "3/" + j, i === j),
      )
      .join("") +
    '</div><div class="panel"><div class="row spread"><h2>' +
    names[i] +
    "</h2><code>" +
    db.name +
    "</code></div><p>" +
    [
      "The main binding includes legacy letter tables. Pages routes current letter reads to FUND_LETTERS_DB. Large market histories are separate files.",
      "The REVERSE_SPLITS service reads its own database. Relationships use application IDs without declared foreign keys. Evidence bytes are in R2.",
      "The dedicated letter store serves reviewed releases. Matching table names in the main database do not imply a second live writer.",
    ][i] +
    '</p><div id="atlas-entity"></div></div>' +
    controls(
      ["All families", ...new Set(Object.keys(tables).map(group))],
      "Find a table or column",
    );
  wire((f, q) => {
    let a = Object.keys(tables).filter(
      (k) =>
        (f === "All families" || group(k) === f) &&
        (k + " " + tables[k].cols.map((c) => c[0]).join(" "))
          .toLowerCase()
          .includes(q),
    );
    return [
      a,
      '<div class="grid">' +
        [...new Set(a.map(group))]
          .map(
            (g) =>
              '<div class="panel">' +
              cap(g) +
              '<div class="chips">' +
              a
                .filter((k) => group(k) === g)
                .map((k) => btn(k, "3/" + i + "/" + k, t === k))
                .join("") +
              "</div></div>",
          )
          .join("") +
        "</div>",
    ];
  });
  let k = t || ["valuation_current", "rs_events", "fl_letters"][i],
    x = tables[k],
    incoming = Object.entries(tables).flatMap(([a, v]) =>
      v.refs.filter((r) => r[1] === k).map((r) => [a, r[0], r[2]]),
    );
  let dbLinks = D.r
    .map((r, j) =>
      r[10] === db.code && r[11].split(" ").includes(k)
        ? btn(r[1], "1/" + j)
        : "",
    )
    .join("");
  $("entity").innerHTML =
    "<h2><code>" +
    k +
    "</code> " +
    tag(x.cols.length + " columns") +
    '</h2><div class="chips">' +
    dbLinks +
    "</div>" +
    [
      ...x.refs.map(
        ([c, b, p]) =>
          "<code>" +
          k +
          "." +
          c +
          " → </code>" +
          btn(b + "." + p, "3/" + i + "/" + b),
      ),
      ...incoming.map(
        ([a, c, p]) =>
          btn(a + "." + c, "3/" + i + "/" + a) +
          "<code> → " +
          k +
          "." +
          p +
          "</code>",
      ),
    ]
      .map((s) => '<div class="row paper">' + s + "</div>")
      .join("") +
    (!incoming.length && !x.refs.length
      ? "<small>No declared foreign keys to or from this table.</small>"
      : "") +
    "<details " +
    (t ? "open" : "") +
    "><summary>Columns, key order and constraints</summary>" +
    tbl(
      ["Column", "Type", "Key", "Required by DDL"],
      x.cols.map(([c, z, p, n]) => [
        esc(c),
        esc(z),
        p ? "Primary " + p : "—",
        n ? "NOT NULL" : "—",
      ]),
    ) +
    "</details>";
}
function views() {
  heading(
    "Dashboard views",
    "Entries from the dashboard health registry. The age limit is a warning boundary, not the update interval. A frozen study can have a very large limit.",
  );
  page.innerHTML =
    controls(["All views", "File", "API"], "Find a view, timestamp or path");
  wire((f, q) => {
    const rows = D.feeds
      .filter(
        (a) =>
          (f === "All views" || f.toLowerCase() === a.kind) &&
          JSON.stringify(a).toLowerCase().includes(q),
      )
      .map((a) => [
        a.hash
          ? link(site + a.hash, a.label)
          : esc(a.label) + "<small>" + esc(a.hash) + "</small>",
        tag(a.kind) +
          "<br><code>" +
          esc(a.api || a.artifact || a.path) +
          "</code>",
        esc((a.stamp_fields || [a.stamp_field]).join(", ")) ||
          "Defined by reader",
        a.max_age_hours ? a.max_age_hours + " h" : "No fixed limit",
      ]);
    return [
      rows,
      tbl(["Dashboard route", "Reads from", "Time field", "Age limit"], rows),
    ];
  });
}
function apis() {
  heading(
    "API routes",
    "Pages function source files grouped by route. Links open code only. Bracketed names are dynamic URL segments. Auth, ingest, reads and actions have different permissions.",
  );
  page.innerHTML =
    controls(
      [
        "All routes",
        ...new Set(D.api.map((k) => k.split("/").slice(0, 3).join("/"))),
      ],
      "Find a route or resource",
    );
  wire((f, q) => {
    let a = D.api.filter(
      (k) => (f === "All routes" || k.startsWith(f)) && k.includes(q),
    );
    return [
      a,
      tbl(
        ["Route pattern", "Handler source"],
        a.map((k) => [
          "<code>/" + k + "</code>",
          src("dashboard/functions/" + k + ".js"),
        ]),
      ),
    ];
  });
}

// Registered dashboard products, including independent clocks for API-only sources.
const routes = [
  "financial-changes",
  "stock-summary",
  "valuation compounders irr-readiness",
  "coverage",
  "documents videos podcasts desk-briefs",
  "memory",
  "news",
  "context rock inflections index-watch",
  "managers-13f",
  "public-funds",
  "letters funds",
  "warrants",
  "spac-tracker",
  "buyback-radar separations activist special-situations",
  "reverse-split-strategy",
  "reverse-splits",
  "split-monitor",
  "shadow",
  "pilot",
  "spx-surface vol-metrics capitulation",
  "technical-summary criticality",
  "market-risk market-risk-components",
  "quotes borrow",
  "portfolio",
  "spx-0dte ls-algo darwin",
  "sleeve-d sleeve-m",
  "paper",
  "data-health",
  "d1",
  "data-health",
];
const est = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York",
  month: "short",
  day: "numeric",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hour12: true,
});
function fmt(v) {
  if (!v || !Number.isFinite(new Date(v).getTime())) return "No timestamp";
  if (typeof v === "string" && /^\d{4}-\d\d-\d\d$/.test(v)) return v;
  return est.format(new Date(v)) + " ET";
}
let checked = 0,
  ghChecked = 0,
  published = "",
  busy = false,
  notice = "";
const bad = ["Failed", "Missing", "Stale", "Degraded", "Unknown"];
const tone = (s) =>
  ["Failed", "Missing", "failure", "timed_out"].includes(s)
    ? "bad"
    : bad.includes(s) || ["cancelled", "action_required"].includes(s)
      ? "warn"
      : ["Current", "success"].includes(s)
        ? "ok"
        : "dim";
function traceHealth(n) {
  const rows = D.feeds.filter((s) => routes[n]?.split(" ").includes(s.id));
  if (!rows.length)
    return "<small>Independent source clock unavailable.</small>";
  return rows
    .map((a) => {
      const st = state(a, Date.now()),
        pl = plan(a, D, Date.now());
      return (
        '<div class="paper">' +
        tag(st, tone(st)) +
        " " +
        esc(a.label) +
        " · " +
        fmt(a.stamp) +
        "<small>Next check · " +
        esc(pl.at ? fmt(pl.at) : pl.note) +
        "</small></div>"
      );
    })
    .join("");
}
const order = [
  "Failed",
  "Missing",
  "Stale",
  "Degraded",
  "Unknown",
  "Empty",
  "Observed",
  "Current",
  "Frozen",
];
function health() {
  const now = Date.now();
  const source = D.feeds
    .map((a) => {
      const st = state(a, now),
        next = plan(a, D, now);
      const run = a.lane_run;
      const shared = next.job === "data-pipeline";
      const latest = run && Number.isSafeInteger(run.id) && run.at
        ? [run.id, run.at, "completed", run.outcome]
        : shared ? null : D.jobs[next.job]?.runs?.[0];
      const failed = ["failure", "timed_out", "action_required"].includes(
        latest?.[3],
      );
      const route = a.id.startsWith("split-feed/")
        ? 16
        : routes.findIndex((ids) => ids.split(" ").includes(a.id));
      const note =
        a.error ||
        [
          a.detail || a.stamp_field,
          a.clock === "us_close" ? "Completed US session" : a.max_age_hours && st !== "Frozen"
            ? a.max_age_hours + " h limit"
            : "",
          a.status && !["api", "fresh", "empty", "missing"].includes(a.status)
            ? a.status
            : "",
        ]
          .filter(Boolean)
          .join(" · ");
      const producer = next.job
        ? link(repo + "actions/workflows/" + next.job + ".yml", next.job)
        : esc(next.note);
      let observed = latest
        ? status(latest)
        : next.job
          ? "No recent sample"
          : "";
      if (run?.job && latest)
        observed += "<small>" + esc([run.job, run.step].filter(Boolean).join(" · ")) + "</small>";
      return {
        st,
        failed,
        latest,
        next,
        label: a.label,
        q: [a.id, a.label, a.api, a.artifact, next.job, st, a.lane]
          .join(" ")
          .toLowerCase(),
        cells: [
          "<b>" +
            esc(a.label) +
            "</b>" +
            '<div class="row source-links">' +
            (route >= 0 ? btn("Trace", "1/" + route) : "") +
            "<details><summary>Source</summary><code>" +
            esc(a.artifact || a.api) +
            "</code>" +
            (a.hash ? link(site + a.hash, "Open view") : "") +
            (a.next_action ? "<small>" + esc(a.next_action) + "</small>" : "") +
            "</details></div>",
          tag(st, tone(st)),
          (a.checked_at ? "Checked " + fmt(a.checked_at) : fmt(a.stamp)) +
            "<small>" +
            esc(note) +
            "</small>" +
            (a.reviewed_at ? "<small>Checked · " + fmt(a.reviewed_at) + "</small>" : "") +
            (a.lane_receipt_at
              ? "<small>Lane receipt · " + fmt(a.lane_receipt_at) + "</small>"
              : ""),
          (next.at ? fmt(next.at) : "—") + "<small>" + producer + "</small>",
          observed || "—",
        ],
      };
    })
    .sort(
      (a, b) =>
        order.indexOf(a.st) - order.indexOf(b.st) ||
        a.label.localeCompare(b.label),
    );
  heading(
    "Source health",
    "Compare each source date with its next scheduled check. A workflow can succeed while skipping an individual feed.",
  );
  if (busy && !checked && !source.length) {
    page.innerHTML = '<p class="display-empty">Reading source dates and workflow results…</p>';
    return;
  }
  page.innerHTML =
    '<div class="summary" role="group" aria-label="Filter by source health">' +
    order
      .map((st) => {
        const count = source.filter((a) => a.st === st).length;
        return count
          ? '<button type="button" class="tag ' + tone(st) + '" data-health="' +
              st + '" aria-pressed="false">' + count + " " + st + "</button>"
          : "";
      })
      .join("") +
    "</div>" +
    '<p class="sub table-note">Registry · ' +
    fmt(published) +
    " &nbsp; · &nbsp; Workflow sample · " +
    (ghChecked ? fmt(ghChecked) : "Unavailable") +
    " · Last 100 runs on main. Observed sources have no age limit.</p>" +
    controls(
      ["All sources", "Needs attention", "Workflow failed", ...order],
      "Search sources or jobs",
    );
  wire((f, q) => {
    const a = source.filter(
      (s) =>
        s.q.includes(q) &&
        (f === "All sources" ||
          s.st === f ||
          (f === "Needs attention" && (bad.includes(s.st) || s.failed)) ||
          (f === "Workflow failed" && s.failed)),
    );
    return [
      a,
      tbl(
        [
          "Source",
          "Health",
          "Last data / as of",
          "Next check · ET",
          "Latest workflow · UTC",
        ],
        a.map((x) => x.cells),
      ),
    ];
  });
}
function render(preserve = false) {
  const [i, a, b] = atlasRoute(location.hash);
  const y = preserve ? scrollY : 0,
    old = page.querySelector("aside")?.scrollTop || 0;
  const q = preserve ? $("query")?.value : "",
    f = preserve ? $("filter")?.value : "";
  const focus = preserve && document.activeElement === $("query");
  if (i === 0) page.innerHTML = home();
  else if (i === 1) {
    page.innerHTML = trace(D.r[+a] ? +a : 0);
    const el = page.querySelector("aside"),
      hit = el.querySelector("[aria-pressed=true]");
    el.scrollTop = old;
    if (
      hit.offsetTop - el.offsetTop - old > el.clientHeight - 45 ||
      hit.offsetTop < el.offsetTop + old
    )
      el.scrollTop = hit.offsetTop - el.offsetTop - 20;
  } else if (i === 2) clock(a || "");
  else if (i === 3) {
    const j = D.db[+a] ? +a : 0;
    databases(j, Object.hasOwn(D.db[j].t, b) ? b : null);
  } else if (i === 4) views();
  else if (i === 5) apis();
  else health();
  if (preserve && $("filter") && f) {
    $("filter").value = f;
    $("query").value = q;
    $("filter").onchange();
    if (focus) $("query").focus({ preventScroll: true });
  }
  window.scrollTo(0, y);
}
async function json(url, external = false) {
  const response = await fetch(url, {
    cache: "no-store",
    signal: AbortSignal.timeout(18000),
    credentials: external ? "omit" : "same-origin",
    referrerPolicy: "no-referrer",
  });
  if (!response.ok) throw Error("HTTP " + response.status);
  return response.json();
}
async function checkGithub() {
  try {
    const report = await json(
      "https://api.github.com/repos/magis-capital-partners/single-stock-investments/actions/runs?branch=main&per_page=100",
      true,
    );
    const runs = runsByWorkflow(report.workflow_runs);
    for (const [k, w] of Object.entries(D.jobs)) w.runs = runs[k] || [];
    ghChecked = Date.now();
    notice = "";
  } catch {
    notice =
      "GitHub run check unavailable. " +
      (ghChecked
        ? "Showing the prior sample."
        : "Workflow results are unknown.");
  }
}
async function check() {
  if (busy || document.hidden || !panel.classList.contains("active")) return;
  busy = true;
  $("reload").disabled = true;
  $("checked").textContent = "Checking sources…";
  let err = "";
  try {
    // Fetch the deployed catalog with every check. Keep the last known
    // schedule if a deployment temporarily makes the catalog unavailable.
    try {
      const latest = await json("atlas/catalog.json");
      if (!latest.jobs || !latest.r?.length || !latest.db?.length) throw Error();
      const first = !D.r.length;
      for (const [key, w] of Object.entries(latest.jobs)) {
        w.runs = D.jobs[key]?.runs || [];
      }
      Object.assign(D, latest, { news: latest.news, publicFunds: latest.publicFunds });
      if (first && timer) render();
    } catch {
      if (!D.r.length) {
        $("checked").textContent = "Catalog unavailable";
        $("error").textContent = "Could not read the Atlas catalog. Choose Check now to retry.";
        return;
      }
      err = "Catalog unavailable. Showing previous schedules and archive clocks. ";
    }
    const github = checkGithub();
    let registry;
    try {
      registry = await json("data/feed_status.json");
      if (!Array.isArray(registry.surfaces) || !registry.surfaces.length)
        throw Error();
      published = registry.generated_at;
      window.DashboardDisplay?.record("data/feed_status.json", registry);
    } catch (error) {
      window.DashboardDisplay?.record("data/feed_status.json", null, error);
      err += "Feed registry could not be read. File clocks are unverified.";
      registry = {
        surfaces: D.feeds
          .filter(
            (s) =>
              !extra.some((a) => a.id === s.id) &&
              !["news", "public-funds"].includes(s.id) &&
              !s.id.startsWith("split-feed/"),
          )
          .map((s) => ({
            ...s,
            error: s.kind === "api" ? null : "Registry unavailable",
          })),
      };
    }
    const rows = [
      ...registry.surfaces,
      ...extra,
      {
        id: "public-funds",
        label: "Public holdings · latest observation",
        kind: "file",
        stamp: D.publicFunds,
        stamp_field: "observed_at",
        artifact: "dashboard/data/holdings/public_sources_receipt.json",
        max_age_hours: 100,
      },
      {
        id: "news",
        label: "Portfolio news",
        kind: "file",
        stamp: D.news,
        stamp_field: "build_time",
        artifact: "dashboard/data/portfolio_news.json",
        max_age_hours: 18,
      },
    ];
    const result = await Promise.all(
      rows.map(async (row) => {
        if (row.kind !== "api") return row;
        if (!/^\/api\/v[12]\//.test(row.api))
          return { ...row, error: "Unexpected API route" };
        try {
          const doc = await json(row.api);
          const clock = readClock(row, doc);
          window.DashboardDisplay?.recordClock?.(row.id, clock);
          return row.id === "split-monitor"
            ? [clock, ...splitSources(doc)]
            : clock;
        } catch (e) {
          const previous = D.feeds.find((s) => s.id === row.id);
          const failed = {
            ...row,
            stamp: previous?.stamp || null,
            status: "failed",
            error:
              "API check failed · " +
              e.message +
              (previous?.stamp ? " · last known date" : ""),
          };
          window.DashboardDisplay?.recordClock?.(row.id, failed);
          if (row.id !== "split-monitor") return failed;
          return [
            failed,
            ...D.feeds
              .filter((s) => s.id.startsWith("split-feed/"))
              .map((s) => ({
                ...s,
                error: "Collector unavailable · last known date",
              })),
          ];
        }
      }),
    );
    D.feeds = result.flat();
    await github;
    checked = Date.now();
    $("checked").textContent = "Checked " + fmt(checked);
    $("error").textContent = [err, notice].filter(Boolean).join(" ");
    if (timer && [1, 2, 4, 6].includes(atlasRoute(location.hash)[0])) render(true);
  } finally {
    busy = false;
    $("reload").disabled = false;
  }
}
let timer;
function due() {
  if (Date.now() - checked >= 600000) check();
}

panel.addEventListener("click", (event) => {
  const target = event.target.closest("[data-go], [data-health]");
  if (!target) return;
  if (target.dataset.go) {
    location.hash = atlasPath(target.dataset.go);
  } else {
    const filter = $("filter");
    const selected = target.dataset.health;
    filter.value = filter.value === selected ? "All sources" : selected;
    filter.onchange();
  }
});
$("reload").onclick = check;

export function open() {
  if (D.r.length) render();
  if (timer) return;
  timer = setInterval(due, 60000);
  document.addEventListener("visibilitychange", due);
  due();
}

export function close() {
  clearInterval(timer);
  timer = null;
  document.removeEventListener("visibilitychange", due);
}
