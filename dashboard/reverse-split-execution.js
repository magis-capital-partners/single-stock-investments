(function (global) {
  "use strict";

  const feed = "/api/v2/portfolio/rs-execution";
  const pilotFeed = "/api/v2/portfolio/rs-pilot";
  const controllers = new WeakMap();
  const price = new Intl.NumberFormat("en-US", {style: "currency", currency: "USD", maximumFractionDigits: 4});
  const dollars = new Intl.NumberFormat("en-US", {style: "currency", currency: "USD", signDisplay: "exceptZero"});
  const dateTime = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York", month: "short", day: "numeric", hour: "numeric",
    minute: "2-digit", second: "2-digit", timeZoneName: "short",
  });
  const eventLabels = {
    order_submitting: "Intent recorded", order_working: "Acknowledged",
    order_filled: "Order complete", order_cancelled: "Cancel confirmed",
    order_rejected: "Rejected", order_uncertain: "Unconfirmed",
    cancel_requested: "Cancel requested", short_fill: "Short filled", cover_fill: "Cover filled",
  };
  const states = {submitting: "Submitting", working: "Working", filled: "Filled",
    cancelled: "Cancelled", rejected: "Rejected", uncertain: "Unconfirmed"};
  const esc = value => String(value ?? "").replace(/[&<>"']/g, c => (
    {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]
  ));
  const date = value => Number.isFinite(Date.parse(value)) ? dateTime.format(new Date(value)) : "—";
  const valueText = (formatter, value) => Number.isFinite(value) ? formatter.format(value) : "—";
  const tone = value => value > 0 ? "rse-positive" : value < 0 ? "rse-negative" : "";
  const terminal = new Set(["filled", "rejected", "cancelled"]);

  function render() {
    const part = (name, start = "") => `<div class="rse-part" data-rse-part="${name}">${start}</div>`;
    return `<section class="rse" data-rs-execution aria-label="Reverse-split live trading">
      <section class="rse-live" data-rse-live data-stale="false" aria-label="Live program">
        <p class="sr-only" role="status" data-rse-voice></p>
        <div class="rse-toolbar"><div class="rse-clock" data-rse-part="clock"></div>
          <div class="rse-tools"><button type="button" data-rse-pilot-refresh>Refresh now</button></div></div>
        ${part("status", '<p class="rse-empty">Loading the latest report.</p>')}${part("now")}${part("upcoming")}${part("decisions")}${part("health")}
        <details class="rse-fold"><summary>Full detail: entry checks, feed timing, orders, fills, timeline and announcements</summary>
          <div data-rse-pilot-content aria-busy="true"><p class="rse-empty">Loading the full detail.</p></div></details>
      </section>
      <details class="rse-paper" data-rse-paper>
        <summary>Paper sessions</summary>
      <div class="rse-toolbar">
        <div class="rse-connection"><span class="rse-dot" data-rse-dot></span><span data-rse-status role="status">Connecting to paper feed</span></div>
        <div class="rse-tools"><label>Paper session <select data-rse-session><option value="">Latest session</option></select></label>
          <button type="button" data-rse-refresh>Refresh</button></div>
      </div>
      <div data-rse-content aria-busy="true"><p class="rse-empty">Loading paper execution.</p></div>
      </details>
    </section>`;
  }

  function table(title, headings, rows, empty) {
    return `<section class="rse-panel"><h3>${title}</h3><div class="rse-table" tabindex="0" role="region" aria-label="${title}">
      <table><thead><tr>${headings.map(heading => `<th scope="col">${heading}</th>`).join("")}</tr></thead>
      <tbody>${rows.length ? rows.join("") : `<tr><td colspan="${headings.length}" class="rse-empty">${empty}</td></tr>`}</tbody></table>
      </div></section>`;
  }

  function metric(title, value, note, style = "") {
    return `<div><dt>${title}</dt><dd class="${style}">${value}</dd><small>${note}</small></div>`;
  }

  const count = value => Number.isSafeInteger(value) && value >= 0 ? value.toLocaleString("en-US") : "—";
  const seconds = value => Number.isFinite(value) ? value.toFixed(1) + " s" : "—";
  function age(later, earlier) {
    const result = (Date.parse(later) - Date.parse(earlier)) / 1000;
    return Number.isFinite(result) && result >= 0 ? result : null;
  }

  function feedClock(feed, observed) {
    const segments = [
      ["Save to upload", age(feed.upload_completed_at, feed.state_at), "save"],
      ["Upload to NY4", age(feed.received_at, feed.upload_completed_at), "transfer"],
      ["Receipt to check", age(observed, feed.received_at), "observe"],
    ];
    const ready = feed.receipt_verified === true && segments.every(([, value]) => value !== null);
    const total = age(observed, feed.state_at);
    const maxAge = Number.isFinite(feed.max_age_seconds) ? feed.max_age_seconds : 120;
    return `<section class="rse-panel rse-pilot-clock"><h3>Feed timing</h3>
      <div><dl class="rse-clocks">
        ${[["State saved", feed.state_at], ["Upload complete", feed.upload_completed_at],
          ["Received on NY4", feed.received_at], ["Checked on NY4", observed]].map(([label, stamp]) =>
            `<div><dt>${label}</dt><dd>${date(stamp)}</dd></div>`).join("")}
      </dl>
      ${ready ? `<div class="rse-age-track" role="img" aria-label="${esc(segments.map(([label, value]) => label + " " + seconds(value)).join(", "))}">
          ${segments.map(([, value, key]) => `<span class="rse-age-${key}" style="width:${100 * value / Math.max(total, maxAge)}%"></span>`).join("")}
        </div>
        <p class="rse-note">${segments.map(([label, value]) => `${label} ${seconds(value)}`).join(" · ")}</p>` : ""}
      <p class="rse-note">Saved-state age at check ${seconds(total)} · ${seconds(maxAge)} limit
        · ${feed.receipt_verified === true ? "Upload receipt verified" : "Awaiting verified upload receipt"}</p></div>
    </section>`;
  }

  function gate(title, state, detail) {
    return `<li data-gate="${state}"><span>${title}</span><strong>${state}</strong><small>${detail}</small></li>`;
  }

  function pilotReview(snapshot) {
    const lag = snapshot.sources_behind || [];
    const due = snapshot.candidates.filter(row => row.review_due_at);
    const review = snapshot.reconciliation || [];
    const watchlist = snapshot.watchlist || [];
    return `${snapshot.feed.fresh === false || lag.length || due.length ? `<ul class="rse-note" role="status">
      ${snapshot.feed.fresh === false ? "<li>Verified Box R feed is overdue.</li>" : ""}
      ${lag.map(row => `<li>${esc(row.source)} needs attention. ${esc(row.reason || "")} Last successful check ${date(row.last_success)}.</li>`).join("")}
      ${due.map(row => `<li>${esc(row.ticker || "Unmapped issuer")} needs review by ${date(row.review_due_at)}. ${esc(row.reason)} ${row.ticket_id ? `Ticket <code>${esc(row.ticket_id)}</code>.` : ""}</li>`).join("")}
    </ul>` : ""}
    ${watchlist.length ? table("Watchlist preparation", ["Symbol", "Filed financials", "Prior splits", "Stock references"],
      watchlist.map(row => `<tr><td>${esc(row.ticker)}</td><td>${esc(String(row.financial_status || "Awaiting review").replaceAll("_", " "))}
      <small>${esc(row.financial_period || "Period unavailable")}</small></td><td>${count(row.verified_prior_splits)}</td>
      <td>${row.identity_ready === true ? "Matched" : "Review required"}</td></tr>`), "") : ""}
    ${review.length ? table("Daily announcement reconciliation", ["Session", "Issuer notices", "SEC notices", "Exchange notices", "Missing or ambiguous"],
      review.map(row => `<tr><td>${esc(row.day)}<small>SEC index ${esc(String(row.sec_index_status).replaceAll("_", " "))}</small></td>
      <td>${count(row.seen_by.issuer)}</td><td>${count(row.seen_by.sec)}</td><td>${count(row.seen_by.exchange)}</td>
      <td>${count(row.unmatched_count)}${row.receipt_scope_truncated ? " · partial receipt coverage" : ""}
      ${row.unmatched.map(notice => `<small>${esc(notice.ticker || notice.title || "Unmapped notice")} · ${esc(notice.source)} · ${esc(String(notice.reason).replaceAll("_", " "))}</small>`).join("")}</td></tr>`), "") : ""}`;
  }

  // The current program trades repeat splits only. The two older ones also held for five sessions.
  const repeatOpen = snapshot => snapshot.entry_method === "repeat_open";
  const fiveSessions = snapshot => ["portfolio_open", "split_open", "repeat_open"].includes(snapshot.entry_method) && snapshot.hold_sessions === 5;

  function contractGate(title, key, snapshot) {
    const rows = snapshot.candidates.filter(row => row.identity_check);
    if (!rows.length) {
      const partial = snapshot.candidates_omitted || snapshot.candidates.some(row =>
        row.entry_deadline && !["audit_only", "expired"].includes(row.outcome));
      return gate(title, partial ? "Unknown" : "Idle",
        partial ? "Candidate checks unavailable in this report" : "No active candidate contract. Check not run.");
    }
    const ticks = fiveSessions(snapshot)
      && snapshot.unknown_ssr_limit === "nbb_plus_tick";
    const aboveBid = row => key === "ssr_check" && (row[key] === "unknown_above_bid_only"
      || (ticks && row[key] === "restricted_above_bid_only"));
    const failed = rows.some(row => !aboveBid(row) && !["pass", "not_run"].includes(row[key]));
    const state = failed ? "Blocked" : rows.some(aboveBid) ? "Conditional"
      : rows.every(row => row[key] === "pass") ? "Pass" : "Not run";
    return gate(title, state, rows.map(row => {
      const detail = row[key] === "not_run" ? "Not run · " + (row.reason || "Earlier checks pending")
        : aboveBid(row) && ticks ? (row[key] === "restricted_above_bid_only" ? "Restricted" : "Unknown")
          + " · One tick above the national best bid only"
        : aboveBid(row) ? "Unknown · Short limit at national best bid + $0.01 only"
        : String(row[key] || "unknown").replaceAll("_", " ");
      return esc((row.ticker || "Unmapped") + " · " + detail);
    }).join("<br>"));
  }

  function sharedAccount(snapshot) {
    const {ticket, watchdog_state: state} = snapshot;
    const current = snapshot.watchdog_current === true;
    const blockers = [];
    if (snapshot.claims_directory_present === false) blockers.push("Claims directory missing");
    if (ticket.halted) blockers.push("Journal halt");
    if (ticket.journal_status === "unavailable") blockers.push("Journal unavailable");
    if (current && ["needs_review", "recovery_required"].includes(state))
      blockers.push(snapshot.watchdog_issue === "flat_confirmation_missing" ? "Flat confirmation missing" : "Watchdog requires review");
    const health = current ? String(state || "unknown").replaceAll("_", " ") : "no current report";
    const recovery = !current || typeof snapshot.broker_recovery_enabled !== "boolean" ? "unconfirmed" : snapshot.broker_recovery_enabled ? "enabled" : "disabled by policy";
    const healthy = current && ["idle", "holding", "watching_ticket"].includes(state) && snapshot.claims_directory_present;
    return gate("Shared-account safeguards", blockers.length ? "Blocked" : healthy ? "Healthy" : "Unknown",
      [blockers.join(" · "), "Watchdog " + esc(health), repeatOpen(snapshot) ? "" : "Broker recovery " + recovery].filter(Boolean).join("<br>"));
  }

  function renderPilot(snapshot) {
    const {feed, ticket} = snapshot;
    const working = ticket.orders.filter(row => !terminal.has(row.state));
    const shortFills = ticket.fills.filter(fill => ticket.orders.some(order => order.ref === fill.ref && order.side === "SELL"));
    const covers = ticket.fills.filter(fill => ticket.orders.some(order => order.ref === fill.ref && order.side === "BUY"));
    const sum = (rows, field) => rows.reduce((total, row) => total + (Number.isFinite(row[field]) ? row[field] : 0), 0);
    const five = fiveSessions(snapshot), repeats = repeatOpen(snapshot);
    const holding = five && snapshot.watchdog_current && snapshot.watchdog_state === "holding" && ticket.shares_short > 0;
    const most = snapshot.max_names, held = most === 1 ? "one name" : Number.isInteger(most) ? most + " names" : "names";
    const minutes = snapshot.entry_window_seconds > 0 ? plural(Math.round(snapshot.entry_window_seconds / 60), "minute") : "a few minutes";
    const note = repeats
      ? `<strong>NY4 · repeat splits, up to ${held} at a time</strong> One limit order after the stock's first trade on its split day, at the opening price or one price step above the best bid, whichever is higher. It rests for up to ${minutes}. The size depends on how much the stock traded the day before, up to ${valueText(wholeDollars, snapshot.target_notional)} a name. The split day is session one. Buying back runs at the end of session ${count(snapshot.hold_sessions)}, early closes included, and needs no permission.`
      : snapshot.entry_method === "portfolio_open" && five
      ? `<strong>NY4 · up to ${held} sharing ${valueText(wholeDollars, snapshot.target_notional)}</strong> First observed splits use the first eligible opening after disclosure only if five sessions finish before the action. Round down to whole adjusted shares. Repeats use the split-day open. Verify by 9:25 ET and enter in the opening minute. Reserve cover days and buy back before the close of session five. Partial fills can leave a remainder.`
      : five ? "<strong>NY4 · split day through session five</strong> Decision before 9:25 ET. Short by limit in the first minute of adjusted trading. Entry counts as session one. Cover by limit in the last minute of session five, including early closes. Emergency exits apply. No routine 20% stop."
      : "<strong>NY4 · same-session pilot</strong> This report covers the announcement strategy with a same-day cover. It does not authorize overnight trading.";
    const pricing = repeats ? "" : five && snapshot.unknown_ssr_limit === "nbb_plus_tick"
      ? " With SSR confirmed or unknown, or a price warning, use one valid tick above the national best bid. With verified clearance and no warning, use the bid. Skip if the limit exceeds the ask or the spread exceeds 1%. No retry after rejection."
      : five && snapshot.unknown_ssr_limit === "nbb_plus_cent"
      ? " Skip confirmed restrictions. With SSR unknown or a price warning, use the national best bid plus $0.01. With verified clearance and no warning, use the bid. Never retry a rejected entry."
      : "";
    return `<p class="rse-note">${note}${pricing}</p><dl class="rse-metrics">
      ${metric("Pilot ceiling", valueText(price, snapshot.target_notional), repeats ? `For each name · ${held} · five sessions` : snapshot.entry_method === "portfolio_open" ? `Score tiers · ${held} · five sessions` : five ? "Score tiers · one name · five sessions" : snapshot.sizing_mode === "score_bands" ? "Score tiers · one name · same day" : "One name · same-day round trip")}
      ${metric("Ready or waiting", count(feed.recent_count), `${count(feed.catalog_count)} retained research records`)}
      ${metric("Live orders", count(ticket.orders.length), `${count(working.length)} pending · ${count(ticket.fills.length)} recorded fills`)}
      ${metric("Shares short", count(ticket.shares_short), holding ? "Target cover " + date(snapshot.planned_cover_at) : ticket.broker_confirmed_flat === true ? "Broker confirmed flat" : "Awaiting broker reconciliation")}
    </dl>
    <p class="rse-note">NY4 · ${esc(snapshot.account)} · Client ${count(snapshot.client_id)} · Session ${esc(snapshot.session_day)}</p>
    <ol class="rse-gates" aria-label="Entry checks at the time of the NY4 report">
      ${gate("Announcement feed", feed.fresh === true ? "Fresh" : "Waiting",
        repeats ? `Split day only · first ${minutes}` : five ? "Split day only · 9:30 to before 9:31 ET" : snapshot.entry_cutoff_et ? `Latest new entry ${esc(snapshot.entry_cutoff_et)} ET, earlier on shortened sessions` :
        `Qualifying premarket releases have ${count((snapshot.premarket_entry_window_seconds ?? 900) / 60)} minutes from the open`)}
      ${contractGate("Approved identity", "identity_check", snapshot)}
      ${contractGate("Borrow", "borrow_check", snapshot)}
      ${contractGate("Halt", "halt_check", snapshot)}
      ${contractGate("SSR", "ssr_check", snapshot)}
      ${sharedAccount(snapshot)}
      ${gate("Live transmission", snapshot.armed === true ? "Armed" : "Disarmed",
        ticket.halted ? "Entry halt in journal" : esc(snapshot.arm_reason || "Awaiting validated arm"))}
    </ol>
    ${feedClock(feed, snapshot.observed_at)}
    ${table("Detected announcements", ["Company", "Publication (ET)", "First receipt (ET)", "First analysis (ET)", "First recorded delivery (ET)", "Entry deadline (ET)", "Score / sizing ceiling", "Pilot outcome"],
      snapshot.candidates.map(row => `<tr><td><strong>${esc(row.ticker || "Identity pending")}</strong><small>${esc(row.company)}</small></td>
        <td>${date(row.published_at)}</td><td>${date(row.first_seen_at)}</td><td>${date(row.first_analysis_at)}${row.first_pass_at ? `<small>Passed ${date(row.first_pass_at)}</small>` : ""}</td>
        <td>${date(row.pilot_received_at)}${row.pilot_pass_received_at ? `<small>Pass delivered ${date(row.pilot_pass_received_at)}</small>` : ""}</td>
        <td>${row.outcome === "audit_only" ? "No entry window" : date(row.entry_deadline)}<small>${repeats ? (row.entry_route === "first" ? "First split, listed only" : "Split-day opening") : row.window === "portfolio_open" ? (row.entry_route === "first" ? "First disclosure opening" : "Adjusted opening minute") : row.window === "split_open" ? "Adjusted opening minute" : row.window === "next_session" ? "Next-session window" : row.window === "premarket" ? "Opening window" : ""}</small></td>
        <td>${Number.isFinite(row.score) ? row.score.toFixed(1) : "—"}${snapshot.sizing_mode === "score_bands" && Number.isFinite(row.score_multiplier) && Number.isFinite(row.target_ceiling) ? `<small>${row.score_multiplier}× · up to ${valueText(price, row.target_ceiling)}</small>` : ""}</td>
        <td><strong>${esc(String(row.outcome || row.result || "Pending").replaceAll("_", " "))}</strong><small>${esc(row.reason || "")}</small>
        ${row.late_stage ? `<small>Late · ${esc(row.late_stage.replaceAll("_", " "))}</small>` : ""}</td></tr>`),
      "No announcements in this session report.")}
    ${snapshot.candidates_omitted ? `<p class="rse-note">${count(snapshot.candidates_omitted)} additional records in the full research audit.</p>` : ""}
    ${pilotReview(snapshot)}
    <p class="rse-note"><a href="#/strategies/reverse-split/shadow">Open the full research and evidence audit</a></p>
    ${table("Live ticket timeline", ["Time (ET)", "Event", "Detail"],
      ticket.events.map(e => `<tr><td>${date(e.at)}</td><td>${esc(e.label)}</td><td>${esc(e.detail || "—")}</td></tr>`),
      "Awaiting a live ticket.")}
    ${table("Live orders", ["Submitted (ET)", "Symbol", "Side", "Status", "Filled / requested", "Limit", "Reference"],
      ticket.orders.map(row => `<tr><td>${date(row.at)}</td><td>${esc(row.ticker)}</td>
        <td>${row.side === "SELL" ? "Short" : "Cover"}</td><td>${esc(states[row.state] || row.state)}</td>
        <td>${count(row.filled)} / ${count(row.shares)}</td><td>${valueText(price, row.limit_price)}</td><td><code>${esc(row.ref)}</code></td></tr>`),
      "Awaiting broker orders.")}
    ${ticket.fills.length ? `<p class="rse-note">Short filled ${count(sum(shortFills, "shares"))} shares
      · covered ${count(sum(covers, "shares"))} · recorded commissions ${valueText(price, sum(ticket.fills, "commission"))}</p>
      ${table("Live fills", ["Time (ET)", "Shares", "Price", "Commission", "Reference"],
        ticket.fills.map(row => `<tr><td>${date(row.at)}</td><td>${count(row.shares)}</td><td>${valueText(price, row.price)}</td>
          <td>${valueText(price, row.commission)}${row.commission_source === "broker" ? "" : "<small>Estimate</small>"}</td>
          <td><code>${esc(row.ref)}</code></td></tr>`), "Awaiting broker fills.")}` : ""}`;
  }

  // The live page is worked out from the last report and the current time alone, so a
  // number turns grey when it gets old even if no newer report arrives.
  const SECOND = 1000, MINUTE = 60 * SECOND, HOUR = 60 * MINUTE, DAY = 24 * HOUR;
  const REPORT_LIMIT = 2 * MINUTE, PRICE_LIMIT = 5 * MINUTE, BORROW_LIMIT = 30 * MINUTE;
  const newYork = {timeZone: "America/New_York"};
  const clockTime = new Intl.DateTimeFormat("en-US", {...newYork, hour: "numeric", minute: "2-digit"});
  const clockSeconds = new Intl.DateTimeFormat("en-US", {...newYork, hour: "numeric", minute: "2-digit", second: "2-digit"});
  const nyStamp = new Intl.DateTimeFormat("sv-SE", {...newYork, dateStyle: "short", timeStyle: "short"});
  const dayName = new Intl.DateTimeFormat("en-US", {timeZone: "UTC", weekday: "short", month: "short", day: "numeric"});
  const wholeDollars = new Intl.NumberFormat("en-US", {style: "currency", currency: "USD", maximumFractionDigits: 0});
  const yearly = new Intl.NumberFormat("en-US", {style: "percent", maximumFractionDigits: 1});
  const points = new Intl.NumberFormat("en-US", {minimumFractionDigits: 1, maximumFractionDigits: 1, signDisplay: "exceptZero"});

  const isDay = day => /^\d{4}-\d{2}-\d{2}$/.test(day ?? "");
  const nyDay = ms => Number.isFinite(ms) ? nyStamp.format(ms).slice(0, 10) : "";
  const addDays = (day, n) => new Date(Date.parse(day + "T12:00:00Z") + n * DAY).toISOString().slice(0, 10);
  const dayText = day => isDay(day) ? dayName.format(Date.parse(day + "T12:00:00Z")) : "No date";
  const when = (ms, now) => !Number.isFinite(ms) ? "at an unknown time"
    : (nyDay(ms) === nyDay(now) ? "" : dayText(nyDay(ms)) + ", ") + clockTime.format(ms);

  // When a New York clock shows this many minutes past midnight. New York is four or five hours behind.
  function newYorkAt(day, minutes) {
    const wall = Date.parse(day + "T00:00:00Z") + minutes * MINUTE;
    const summer = wall + 4 * HOUR;
    return nyStamp.format(summer).slice(-5) === new Date(wall).toISOString().slice(11, 16) ? summer : summer + HOUR;
  }
  function session(day) {
    const known = global.MarketSessions;
    const open = known?.session(day) ?? ![0, 6].includes(new Date(day + "T12:00:00Z").getUTCDay());
    if (!open) return null;
    const early = known?.calendar.early[day.slice(0, 4)]?.includes(day.slice(5));
    return {day, open: newYorkAt(day, 570), close: newYorkAt(day, early ? 780 : 960)};
  }
  function nearestSession(day, step) {
    let found = null;
    for (let i = 0; !found && i < 12; i++) found = session(addDays(day, i * step));
    return found;
  }
  // The session to judge ages by: today's from five minutes before the open, until then the one before.
  // Nothing new is expected after a close, so ages are measured up to it.
  function marketNow(now) {
    const today = nyDay(now), hours = session(today);
    const current = hours && now >= hours.open - 5 * MINUTE ? hours : nearestSession(addDays(today, -1), -1);
    const next = hours && now < hours.open ? hours : nearestSession(addDays(today, 1), 1);
    return {...current, next, live: now < current.close, due: Math.min(now, current.close)};
  }

  // How long to wait before asking again: less near the open, and near the close while a short is open.
  function refreshDelay(now, holding) {
    const hours = session(nyDay(now)), busy = [];
    if (hours) busy.push([hours.open - 5 * MINUTE, hours.open + 5 * MINUTE]);
    if (hours && holding) busy.push([hours.close - 45 * MINUTE, hours.close + 5 * MINUTE]);
    if (busy.some(([from, to]) => now >= from && now < to)) return 15 * SECOND;
    return Math.min(MINUTE, ...busy.map(([from]) => from - now).filter(wait => wait > 0));
  }

  function duration(ms) {
    const total = Math.max(0, Math.floor(ms / SECOND)), minutes = Math.floor(total / 60), hours = Math.floor(minutes / 60);
    if (total < 60) return total + " s";
    if (minutes < 60) return minutes + " min";
    return hours < 48 ? hours + " h" + (minutes % 60 ? ` ${minutes % 60} min` : "") : Math.floor(hours / 24) + " days";
  }
  // A limit is exact: 150 seconds reads "2 min 30 s".
  const limitText = ms => duration(ms) + (ms > MINUTE && ms < HOUR && ms % MINUTE ? ` ${Math.round(ms % MINUTE / SECOND)} s` : "");
  // Ages move in five-second steps so the page stays calm. Countdowns tick through the last hour.
  const steady = ms => duration(ms < MINUTE ? ms - ms % (5 * SECOND) : ms);
  const ago = ms => ms < 5 * SECOND ? "just now" : steady(ms) + " ago";
  function until(ms) {
    const left = Math.max(0, Math.ceil(ms / SECOND));
    return left >= 3600 ? duration(ms) : left >= 60 ? `${Math.floor(left / 60)} min ${String(left % 60).padStart(2, "0")} s` : left + " s";
  }

  const sentence = value => {
    const text = String(value || "unknown").replaceAll("_", " ");
    return esc(text.charAt(0).toUpperCase() + text.slice(1));
  };
  const plural = (n, one, many = one + "s") => `${count(n)} ${n === 1 ? one : many}`;
  const ordinal = n => n + (["st", "nd", "rd"][((n + 90) % 100 - 10) % 10 - 1] || "th");
  const names = list => list.length < 2 ? list.join("") : list.length < 4
    ? list.slice(0, -1).join(", ") + " and " + list.at(-1) : `${list[0]}, ${list[1]} and ${list.length - 2} more`;
  const joined = list => list.filter(Boolean).join(", ");
  const size = bytes => bytes >= 1e6 ? +(bytes / 1e6).toFixed(1) + " MB" : Math.round(bytes / 1e3) + " KB";
  const percent = value => Number.isFinite(value) ? points.format(value) + "%" : "";

  const small = text => text ? `<small>${text}</small>` : "";
  const strong = text => `<strong>${text}</strong>`;
  const value = (text, style = "") => `<span class="rse-value ${style}">${text}</span>`;
  const glyphs = {good: "✓", bad: "✕", warn: "!", missing: "?", wait: "○", none: "–"};
  const mark = (kind, text) => `<span class="rse-mark" data-tone="${kind}"><i aria-hidden="true">${glyphs[kind]}</i> ${text}</span>`;
  const meter = (share, kind = "good") => `<span class="rse-meter" data-tone="${kind}" aria-hidden="true"><i style="width:${
    Math.round(100 * Math.min(1, Math.max(0, share || 0)))}%"></i></span>`;
  const gauge = (share, kind, text) => `<span class="rse-gauge">${share >= 0 ? meter(share, kind) : ""}<span>${text}</span></span>`;

  // A number with its age. Past the limit both turn grey, and the words say so.
  const isOld = (stamp, limit, view) => !(view.due - Date.parse(stamp) <= limit);
  function aged(text, stamp, limit, view, lead = "") {
    const at = Date.parse(stamp), old = isOld(stamp, limit, view);
    const age = Number.isFinite(at) ? ago(view.now - at) + (old ? `, over its ${duration(limit)} limit` : "") : "age unknown";
    return value(text, old ? "rse-old" : "") + small(joined([lead, age]));
  }

  const panel = (title, note, body) => `<section class="rse-panel" aria-label="${title}"><h3>${title}${small(note)}</h3>${body}</section>`;
  const empty = text => `<p class="rse-empty">${text}</p>`;
  const absent = (view, name) => empty(view.unreadable.includes(name)
    ? "This part of the report could not be read. The rest is shown." : "Not in this report.");
  // On a phone each row stacks, and data-label puts the column name beside its value.
  function grid(kind, title, headings, rows) {
    const cell = (html, i) => i ? `<td data-label="${headings[i]}">${html}</td>` : `<th scope="row">${html}</th>`;
    return `<div class="rse-rows" data-grid="${kind}"><table aria-label="${title}">
      <thead><tr>${headings.map(text => `<th scope="col">${text}</th>`).join("")}</tr></thead>
      <tbody>${rows.map(([key, ...cells]) => `<tr data-key="${esc(key)}">${cells.map(cell).join("")}</tr>`).join("")}</tbody></table></div>`;
  }

  const sameStock = (a, b) => a.conid && b.conid ? a.conid === b.conid : a.ticker === b.ticker;

  // What is open, checked three ways: the list, the recorded share count, and what today's orders sold.
  // `count` stays null when they disagree or the report cannot say, so doubt never reads as "nothing open".
  function openShorts(snapshot) {
    const {positions, ticket = {}, unreadable_sections: unreadable = [], positions_omitted: omitted = 0} = snapshot;
    const rows = (positions || []).filter(row => row.shares > 0), listed = rows.reduce((sum, row) => sum + row.shares, 0);
    const sold = new Map();
    for (const order of (ticket.orders || []).filter(order => order.filled > 0 && !rows.some(row => sameStock(row, order)))) {
      const key = order.conid ?? order.ticker;
      sold.set(key, (sold.get(key) || 0) + (order.side === "BUY" ? -order.filled : order.filled));
    }
    const loose = [...sold.values()].reduce((sum, shares) => sum + Math.max(0, shares), 0);
    const unlisted = omitted ? 0 : Math.max(listed + loose, ticket.shares_short || 0) - listed;
    if (unlisted) return {rows, count: null, shares: listed + unlisted, unlisted: positions ? unlisted : 0};
    if (rows.length) return {rows, count: rows.length + omitted, shares: listed, unlisted: 0};
    const readable = !unreadable.includes("positions") && ticket.journal_status !== "unavailable";
    const none = readable && (ticket.shares_short === 0 || Boolean(positions) || ticket.journal_status === "missing");
    return {rows, count: none ? 0 : null, shares: none ? 0 : null, unlisted: 0};
  }

  // Where a short is on its way out. The clock can move it on before the next report does.
  function stage(row, now) {
    const {state, window_opens_at: opens} = row.exit || {};
    if (state === "attention" || state === "overdue") return state;
    if (now - Date.parse(row.due_at) > REPORT_LIMIT) return "unconfirmed";
    return now >= Date.parse(opens) || state === "window_open" || state === "closing" ? "window" : "holding";
  }

  // A feed is judged by its age when the report was written. Between reports its age keeps growing
  // here, so past the limit it turns grey ("was on time") without raising an alarm.
  function feedState(item, view) {
    const at = Date.parse(item.at), limit = item.limit_seconds > 0 ? item.limit_seconds * SECOND : NaN;
    const then = view.observed - at, age = Math.max(0, view.live ? view.now - at : then);
    const state = item.state === "ok" && then > limit ? "late" : item.state;
    const old = state === "ok" && age > limit;
    const [kind, text] = old ? ["none", "Was on time"]
      : {ok: ["good", "On time"], late: ["warn", "Late"], down: ["bad", "Down"]}[state] || ["missing", "Unknown"];
    return {kind, text, old, share: age / limit, failed: ["late", "down"].includes(state) ? text.toLowerCase() : "",
      note: !Number.isFinite(at) ? "No time given" : steady(age) + (limit > 0 ? " of " + limitText(limit) : ""),
      last: `Last update ${when(at, view.now)}${limit > 0 ? ", limit " + limitText(limit) : ""}.`};
  }

  function look(snapshot, now) {
    const market = marketNow(now), observed = Date.parse(snapshot.observed_at), ahead = observed - now > MINUTE;
    const unreadable = snapshot.unreadable_sections || [];
    return {
      ...market, snapshot, now, observed, ahead, unreadable, orders: snapshot.ticket?.orders || [], shorts: openShorts(snapshot),
      stale: ahead || !(market.due - observed <= REPORT_LIMIT),
      detailed: unreadable.length > 0 || ["upcoming", "positions", "decisions", "health", "scoreboard"].some(name => snapshot[name]),
    };
  }

  const offReasons = {
    "arm expired": "Your permission has expired",
    "arm file absent": "No permission on file", "no arm file configured": "No permission on file",
    "arm policy hash mismatch": "Your permission is for different settings",
    "arm account mismatch": "Your permission names another account",
    "arm client mismatch": "Your permission names another connection",
    "arm schema or launch mode mismatch": "Your permission belongs to the older program",
    "automatic arm sizing limits mismatch": "The limits in your permission differ from the settings",
    "automatic arm Gateway authorization mismatch": "Your permission names another Gateway rule",
    "valid portfolio entry dates required": "The dates in your permission can't be used",
    "Host not approved": "This machine is not approved to trade",
    "outside owner-authorized portfolio entry dates": "Today is outside the dates you approved",
  };
  const offReason = reason => offReasons[reason] || (reason ? sentence(reason) : "No reason given");
  const whyOff = snapshot => offReason(snapshot.host_approved === false ? "Host not approved" : snapshot.arm_reason);

  function trading(snapshot) {
    const stop = snapshot.scoreboard?.stop;
    if (snapshot.armed !== true) return snapshot.exits_need_permission === false && openShorts(snapshot).count !== 0
      ? ["warn", "Exits only", whyOff(snapshot) + ". Open shorts still close on time"]
      : snapshot.launch_mode === "rehearsal" ? ["wait", "Practice", "No order is sent"] : ["none", "Off", whyOff(snapshot)];
    if (stop?.state && stop.state !== "running") return ["warn", "Paused", esc(stop.reason || "A stop rule fired")];
    if (snapshot.ticket?.halted) return ["warn", "Paused", "New shorts are on hold"];
    if (snapshot.entry_authorized_today === false) return ["warn", "Exits only", offReason(snapshot.entry_arm_reason)];
    return ["good", "On", "New shorts allowed" + (isDay(snapshot.entry_through) ? " through " + dayText(snapshot.entry_through) : "")];
  }

  function nextEvent(view) {
    const {snapshot, now, shorts} = view, events = [], openings = new Map(), blocked = [];
    const late = shorts.rows.find(row => ["overdue", "unconfirmed"].includes(stage(row, now)));
    if (late) return {text: "Buy back " + esc(late.ticker), note: "Was due " + when(Date.parse(late.due_at), now)};
    for (const row of shorts.rows) {
      const opens = Date.parse(row.exit?.window_opens_at), due = Date.parse(row.due_at), ticker = esc(row.ticker);
      if (stage(row, now) === "window") events.push([due, ticker + " buy-back window closes"]);
      else events.push(opens > now ? [opens, ticker + " buy-back window opens"] : [due, ticker + " is due to be bought back"]);
    }
    if (!shorts.rows.length && shorts.shares > 0) events.push([Date.parse(snapshot.planned_cover_at), "Planned buy-back"]);
    const entry = (snapshot.entry_window_seconds > 0 ? snapshot.entry_window_seconds : 60) * SECOND;
    for (const row of snapshot.upcoming?.rows || []) {
      const day = row.entry_day || row.trading_date, hours = isDay(day) ? session(day) : null;
      const sold = shorts.rows.some(short => short.ticker === row.ticker && nyDay(Date.parse(short.entry_at)) === day);
      if (!hours || sold || now >= hours.open + entry) continue;
      if (row.state === "blocked") blocked.push([hours.open, esc(row.ticker)]);
      if (["ready", "waiting"].includes(row.state)) openings.set(hours.open, [...(openings.get(hours.open) || []), esc(row.ticker)]);
    }
    for (const [open, tickers] of openings) events.push(now < open
      ? [open, names(tickers) + " can be sold short"] : [open + entry, names(tickers) + " entry window closes"]);
    const [at, text] = events.filter(([time]) => time > now).sort((a, b) => a[0] - b[0])[0] || [view.next.open, "The market opens"];
    const missed = blocked.filter(([open]) => open <= at).map(([, ticker]) => ticker);
    return {text, wait: until(at - now), note: when(at, now) + (missed.length ? ". Due by then but blocked: " + names(missed) : "")};
  }

  function staleText(view, link) {
    const {now, observed, live} = view;
    if (view.ahead) return ["The report is dated ahead of this clock", `It says ${when(observed, now)}, so no age on this page can be trusted.`];
    const last = Number.isFinite(observed) ? `The last report is from ${when(observed, now)}, ${ago(now - observed)}.` : "The last report has no time.";
    const cause = link.error ? esc(link.error) : nyDay(observed) < view.day ? "None has arrived for the latest session."
      : live ? "One is due every minute while the market is open." : "Reports stopped before the close.";
    return ["This page is out of date", `${last} ${cause} Everything below is from that report.`];
  }

  // Most urgent first. Red means a short may be unsafe, or this page cannot see whether it is. The rest is amber.
  function problems(view, link) {
    const {snapshot, now, shorts, unreadable} = view, {ticket = {}, health, scoreboard} = snapshot, found = [];
    const red = (text, detail = "") => found.push({kind: "bad", text, detail});
    const amber = (text, detail = "") => found.push({kind: "warn", text, detail});

    if (view.stale && link.waiting !== "back") red(...staleText(view, link));
    for (const row of shorts.rows) {
      const ticker = esc(row.ticker), left = plural(row.shares, "share"), due = Date.parse(row.due_at), note = esc(row.exit?.note || "");
      const at = stage(row, now);
      if (at === "overdue") red(ticker + " is overdue", `${left} still short${now > due ? ` ${duration(now - due)} after the deadline` : ""}. ${note}`);
      if (at === "unconfirmed") red(ticker + " is not confirmed closed", `It was due ${when(due, now)}. The last report still shows ${left} short.`);
      if (at === "attention") red(ticker + " needs attention", note || "The program flagged this short.");
    }
    if (shorts.unlisted) red("A short may be missing from the list",
      `The trade records show ${plural(shorts.shares, "share")} short. The list accounts for ${count(shorts.shares - shorts.unlisted)}.`);
    if (snapshot.positions_omitted) red(plural(snapshot.positions_omitted, "open short") + " not shown", "The list is longer than this page accepts.");
    if (unreadable.includes("positions")) red("The list of open shorts could not be read", "Check the broker account for open shorts.");
    if (ticket.journal_status === "unavailable") red("The program can't read its trade records", "What is open is unknown.");
    for (const order of view.orders.filter(row => row.state === "uncertain"))
      red(`An order for ${esc(order.ticker)} is unconfirmed`, "The broker has not confirmed it, so shares may have traded.");
    if (snapshot.armed === false && shorts.shares > 0 && snapshot.exits_need_permission !== false) red("Trading is off while a short is open", whyOff(snapshot) + ". The buy-back may not run.");
    if (snapshot.watchdog_state === "recovery_required") red("The safety monitor asks for a manual recovery");
    if (snapshot.watchdog_state === "needs_review") red(snapshot.watchdog_issue === "flat_confirmation_missing"
      ? "The broker has not confirmed that the last trade is closed" : "The safety monitor asks for a review",
      snapshot.watchdog_reason ? esc(snapshot.watchdog_reason).replace(/\.*$/, ".") : "");
    if (snapshot.watchdog_current === false && view.live) (shorts.count === 0 ? amber : red)("The safety monitor has not reported");

    if (link.error && !view.stale) amber("The latest report could not be loaded", esc(link.error));
    if (scoreboard?.stop?.state && scoreboard.stop.state !== "running") amber("A stop rule has fired", esc(scoreboard.stop.reason || ""));
    if (ticket.halted) amber("New shorts are on hold", "The timeline in the full detail has the reason.");
    if (snapshot.claims_directory_present === false) amber("New orders are blocked", "The record that keeps programs out of each other's stocks is missing.");
    for (const item of health?.items || []) {
      const feed = feedState(item, view);
      if (feed.failed) amber(`${esc(item.label || item.name)}: ${feed.failed}`, feed.last);
    }
    if (!health && snapshot.feed?.fresh === false) amber("The announcement feed is late");
    if (!health) for (const row of snapshot.sources_behind || []) amber(sentence(row.source) + ": behind", esc(row.reason || ""));
    if (snapshot.upcoming && nyDay(Date.parse(snapshot.upcoming.at)) < view.day) amber("The list of coming splits is old", `It was made ${when(Date.parse(snapshot.upcoming.at), now)}.`);
    if (health?.file?.limit > 0 && health.file.bytes >= .75 * health.file.limit)
      amber(`The trading file is ${health.file.bytes > health.file.limit ? "over" : "close to"} its size limit`, `${size(health.file.bytes)} of ${size(health.file.limit)}.`);
    if (health?.release?.state === "behind") amber("The program is running an older version", `Running ${esc(health.release.running)}, expected ${esc(health.release.expected)}.`);
    if (health?.rehearsal && health.rehearsal.state !== "clean") amber("The last rehearsal was not clean", esc(health.rehearsal.detail || ""));
    const parts = {upcoming: "coming splits", decisions: "decisions", health: "health", scoreboard: "scoreboard"};
    for (const name of unreadable.filter(name => parts[name])) amber(`The ${parts[name]} part of the report could not be read`);
    return found;
  }

  function verdict({kind, text, detail = ""}, rest = [], stale = false) {
    const line = row => mark(row.kind, strong(row.text)) + (row.detail ? ` <span>${row.detail}</span>` : "");
    return `<div class="rse-verdict" data-tone="${kind}" data-stale="${stale}"><p>${line({kind, text, detail})}</p>
      ${rest.length ? `<details data-key="more"><summary>${plural(rest.length, "more problem")}</summary>
        <ul>${rest.map(row => `<li>${line(row)}</li>`).join("")}</ul></details>` : ""}</div>`;
  }

  function clockPart(now, link, view) {
    const fast = refreshDelay(now, view?.shorts.count !== 0) === 15 * SECOND;
    return `${!view ? "" : strong(view.ahead ? "Report dated " + when(view.observed, now) : "Last report " + ago(now - view.observed))}
      <span>${link.waiting ? "Getting the latest report" : `Refreshes every ${fast ? 15 : 60} s`}</span>
      <span>${clockTime.format(now)} in New York${marketNow(now).live ? "" : ", market closed"}</span>`;
  }

  function statusPart(view, issues, link) {
    const {snapshot, shorts} = view, [first, ...rest] = issues, most = snapshot.max_names;
    const [kind, state, reason] = trading(snapshot), next = nextEvent(view);
    const open = shorts.count !== null ? count(shorts.count) + (Number.isInteger(most) ? " of " + most : "")
      : mark("missing", shorts.shares > 0 ? plural(shorts.shares, "share") : "Unknown");
    const which = shorts.rows.length ? names(shorts.rows.map(row => esc(row.ticker)))
      : shorts.count === 0 ? "Nothing open" : shorts.shares > 0 ? "This report does not name them" : "This report does not say";
    return `${first ? verdict(first, rest, view.stale && link.waiting !== "back")
      : verdict(view.stale ? {kind: "wait", text: "Getting the latest report"} : {kind: "good", text: "No problems reported"})}
      <dl class="rse-band">
        <div><dt>Trading</dt><dd>${mark(kind, state)}</dd><dd>${small(reason)}</dd></div>
        <div><dt>Open shorts</dt><dd>${open}</dd><dd>${small(which)}</dd></div>
        <div><dt>Next</dt><dd>${next.text}${next.wait ? " in " + strong(next.wait) : ""}</dd><dd>${small(next.note)}</dd></div>
      </dl>
      ${view.detailed ? "" : `<p class="rse-note">This report is from the older program. Prices, coming splits, decisions and the scoreboard appear here after its next update.</p>`}`;
  }

  const boughtBack = (row, orders) => orders.filter(order => order.side === "BUY" && order.filled > 0 && sameStock(row, order))
    .reduce((sum, order) => sum + order.filled, 0);

  function buyBack(row, view) {
    const {now, orders} = view, exit = row.exit || {}, at = stage(row, now), bought = boughtBack(row, orders);
    const opens = Date.parse(exit.window_opens_at), due = Date.parse(row.due_at), last = Date.parse(exit.last_attempt_at);
    const start = Number.isFinite(opens) ? opens : due;
    const headline = {
      holding: () => Number.isFinite(start) ? `${start === opens ? "Opens" : "Due"} in ${strong(until(start - now))}` : "No date given",
      window: () => mark("wait", exit.state === "closing" ? "Buying back" : "Window open") + (due > now ? `, closes in ${strong(until(due - now))}` : ""),
      overdue: () => mark("bad", strong("Overdue" + (now > due ? " by " + duration(now - due) : ""))),
      unconfirmed: () => mark("bad", strong("Not confirmed closed")),
      attention: () => mark("bad", strong("Needs attention")),
    }[at]();
    const total = bought + row.shares;
    return value(headline) + small(at === "holding" ? when(start, now) : "Due " + when(due, now))
      + (bought || at !== "holding" ? meter(bought / total) + small(`${count(bought)} of ${plural(total, "share")} bought back today`) : "")
      + (exit.attempts > 0 ? small(joined([`${exit.max_attempts > 0 ? count(exit.attempts) + " of " : ""}${plural(exit.max_attempts > 0 ? exit.max_attempts : exit.attempts, "try", "tries")} used`,
        Number.isFinite(last) ? "last " + ago(now - last) : ""])) : "")
      + small(esc(exit.note || ""));
  }

  function profit(row, view) {
    const {gross, borrow_cost: borrow, net} = row;
    const other = [gross, borrow, net].every(Number.isFinite) ? net - gross + borrow : 0;
    const parts = [["price", gross], ["borrow", Number.isFinite(borrow) ? -borrow : null], ["other costs", Math.abs(other) >= .005 ? other : null]];
    return value(strong(valueText(dollars, net)), isOld(row.mark_at, PRICE_LIMIT, view) ? "rse-old" : tone(net))
      + small(joined(parts.map(([label, part]) => Number.isFinite(part) ? `${label} ${dollars.format(part)}` : "")));
  }

  function sessionCount({session_number: n, sessions_total: total}) {
    if (!Number.isInteger(n) || !(total > 0 && total <= 10)) return "Not given";
    const pips = Array.from({length: total}, (_, i) => `<i data-on="${i + 1 < n ? "done" : i + 1 === n ? "now" : ""}"></i>`);
    return value(`${n} of ${total}`) + `<span class="rse-pips" aria-hidden="true">${pips.join("")}</span>`;
  }

  function orderLine(row) {
    const selling = row.side === "SELL", sent = Date.parse(row.at);
    return `<li data-key="${esc(row.ref)}">${mark(row.state === "uncertain" ? "bad" : "wait", `${selling ? "Selling" : "Buying back"} ${strong(esc(row.ticker))}`)}
      ${count(row.filled)} of ${plural(row.shares, "share")} at ${valueText(price, row.limit_price)} or ${selling ? "higher" : "lower"}.
      ${esc(states[row.state] || row.state)}${Number.isFinite(sent) ? ", sent " + clockSeconds.format(sent) : ""}.</li>`;
  }

  function nowPart(view) {
    const {snapshot, shorts, now} = view, planned = Date.parse(snapshot.planned_cover_at);
    const working = view.orders.filter(row => !terminal.has(row.state));
    const openTable = () => grid("open", "Open shorts", ["Stock", "Sold at", "Price now", "Profit after borrow", "Session", "Buy-back window"],
      shorts.rows.map(row => [row.conid ?? row.ticker,
        strong(esc(row.ticker)) + small(plural(row.shares, "share") + " short"),
        value(valueText(price, row.entry_price)) + small(when(Date.parse(row.entry_at), now)),
        Number.isFinite(row.mark) ? aged(price.format(row.mark), row.mark_at, PRICE_LIMIT, view, row.mark_source ? sentence(row.mark_source) : "") : "No price",
        profit(row, view), sessionCount(row), buyBack(row, view)]));
    return panel("Open shorts", "", (shorts.rows.length ? openTable() : empty(shorts.count === 0 ? "Nothing is open."
      : shorts.shares > 0 ? `${plural(shorts.shares, "share")} short.${planned > now ? ` Buy-back planned ${when(planned, now)}, in ${until(planned - now)}.` : ""}
        Price and profit are not in this report.` : "This report does not say what is open."))
      + (working.length ? `<ul class="rse-lines" aria-label="Orders in the market">${working.map(orderLine).join("")}</ul>` : ""));
  }

  // How each check reads when it passed, failed or is missing, in the order shown.
  const checkNames = {
    terms: ["Split terms"], announcement: ["Announcement"], repeat: ["Repeat split", "Not a repeat split", "Split history missing"],
    release_time: ["Release time"], score: ["Score"], trading_volume: ["Trading volume", "Too little trading"], contract: ["Broker listing"], borrow_fee: ["Borrow fee"],
    shares_available: ["Shares to borrow"], halt: ["Not halted", "Halted", "Halt status missing"], short_sale_rule: ["Short-sale rule"],
    slot: ["Free slot", "No free slot", "Free slots unknown"], trading_on: ["Trading on", "Trading off", "Trading permission unknown"],
  };
  const checkOrder = Object.keys(checkNames);
  function checkText({name, state}) {
    const [passed, failed = passed + " failed", missing = passed + " missing"] = checkNames[name] || [sentence(name)];
    return state === "fail" ? failed : state === "pass" || state === "later" ? passed : missing;
  }

  function checkList({state, checks = []}) {
    const place = ({name}) => checkOrder.includes(name) ? checkOrder.indexOf(name) : checkOrder.length;
    const sorted = [...checks].sort((a, b) => place(a) - place(b));
    const passed = sorted.filter(check => check.state === "pass"), later = sorted.filter(check => check.state === "later");
    const stops = sorted.filter(check => !passed.includes(check) && !later.includes(check));
    const list = rows => rows.map(checkText).join(", ");
    const head = {ready: ["good", "Ready"], waiting: ["wait", "Waiting"],
      blocked: ["bad", stops.length ? "Blocked by " + plural(stops.length, "check") : "Blocked, no reason given"]}[state] || ["missing", sentence(state)];
    return value(mark(head[0], strong(head[1])))
      + (stops.length ? `<ul class="rse-stops">${stops.map(check =>
        `<li>${mark(check.state === "fail" ? "bad" : "missing", strong(checkText(check)))} ${small(esc(check.detail || ""))}</li>`).join("")}</ul>` : "")
      + (later.length ? small(mark("wait", "Known at the open: " + list(later))) : "")
      + (passed.length ? `<details data-key="passed"><summary>${mark("good", "Passed: " + list(passed))}</summary><ul>${[...passed, ...later].map(check =>
        `<li>${strong(checkText(check))} ${esc(check.detail || "No detail given")}</li>`).join("")}</ul></details>` : "");
  }

  function upcomingPart(view) {
    const {snapshot, now} = view, plan = snapshot.upcoming, title = "Next ten sessions";
    if (!plan) return view.detailed ? panel(title, "", absent(view, "upcoming")) : "";
    const today = nyDay(now), made = Date.parse(plan.at), days = plan.sessions || [];
    const sorted = [...plan.rows].sort((a, b) => String(a.trading_date).localeCompare(String(b.trading_date)));
    const rows = sorted.filter(row => row.state !== "excluded"), never = sorted.filter(row => row.state === "excluded");
    const rules = [...new Set(rows.map(row => row.order?.rule).filter(Boolean))];
    const about = row => joined([row.split_number > 0 ? ordinal(row.split_number) + " split" : "", row.ratio > 0 ? "1 for " + row.ratio : ""]);
    const near = {[today]: "Today", [addDays(today, 1)]: "Tomorrow"};
    const borrow = ({apr, shares, at}) => aged(Number.isFinite(apr) ? yearly.format(apr) + " a year" : "No fee", at, BORROW_LIMIT, view,
      Number.isFinite(shares) ? plural(shares, "share") : "No share count");
    const order = ({state, order: {shares, price_basis: basis, rule}}) => value(plural(shares, "share"))
      + small(joined([basis > 0 ? `about ${wholeDollars.format(shares * basis)} at ${price.format(basis)}` : "", state === "blocked" ? "if it clears" : ""]))
      + (rules.length > 1 ? small(esc(rule || "")) : "");
    const reasons = row => (row.checks || []).filter(check => !["pass", "later"].includes(check.state))
      .map(check => checkText(check) + (check.detail ? ": " + esc(check.detail) : "")).join(". ") || "No reason given";
    const note = joined([days.length ? `${dayText(days[0])} to ${dayText(days.at(-1))}` : "", "list made " + when(made, now)]);
    return panel(title, nyDay(made) < view.day ? `<span class="rse-old">${note}</span>` : note,
      (rows.length ? grid("plan", title, ["Split day", "Stock", "Checks", "Score", "Borrow", "Order"], rows.map(row => [row.candidate_id ?? row.ticker,
        strong(dayText(row.trading_date)) + small(near[row.trading_date]) + (row.entry_day && row.entry_day !== row.trading_date ? small("Sells " + dayText(row.entry_day)) : ""),
        strong(esc(row.ticker || "No ticker")) + small(esc(row.company || "")) + small(about(row)),
        checkList(row), Number.isFinite(row.score) ? value(row.score.toFixed(1)) : "None",
        row.borrow ? borrow(row.borrow) : "None", row.order ? order(row) : "None"])) : empty("No split the program could trade in these sessions."))
      + (rules.length === 1 ? `<p class="rse-foot">How it sells: ${esc(rules[0])}.</p>` : "")
      + (never.length ? `<details class="rse-foot" data-key="never"><summary>${plural(never.length, "more split")} the program will not trade</summary><ul>${never.map(row =>
        `<li>${strong(esc(row.ticker || row.company))} ${joined([dayText(row.trading_date), about(row)])}. ${reasons(row)}.</li>`).join("")}</ul></details>` : "")
      + (plan.omitted > 0 ? `<p class="rse-foot">${plural(plan.omitted, "more split")} did not fit in the report.</p>` : ""));
  }

  const outcomes = {traded: ["good", "Traded"], practiced: ["wait", "Practiced"], not_filled: ["wait", "Not filled"], refused: ["none", "Refused"],
    not_eligible: ["none", "Not eligible"], missed: ["warn", "Missed"]};

  function liveResult({ticker, fill, live}, day, view) {
    const open = view.shorts.rows.find(short => short.ticker === ticker && nyDay(Date.parse(short.entry_at)) === day);
    if (open) return value(valueText(dollars, open.net), isOld(open.mark_at, PRICE_LIMIT, view) ? "rse-old" : tone(open.net)) + small("so far, still open");
    if (Number.isFinite(live?.return_pct)) return value(percent(live.return_pct), tone(live.return_pct))
      + small(joined([Number.isFinite(live.net) ? dollars.format(live.net) : "", live.exit > 0 ? "bought back at " + price.format(live.exit) : ""]));
    return fill ? "Not in this report" : "No trade";
  }
  function modelResult(model) {
    if (!model) return "None";
    const prices = joined([model.entry > 0 ? "sold at " + price.format(model.entry) : "", model.exit > 0 ? "bought back at " + price.format(model.exit) : ""]);
    return (Number.isFinite(model.return_pct) ? value(percent(model.return_pct), tone(model.return_pct)) : "Not finished") + small(prices);
  }
  function orderResult({order, fill}) {
    if (!order && !fill) return "No order";
    if (!fill && order.state === "not_sent") return "Not sent" + small(`${plural(order.shares, "share")} at about ${valueText(price, order.limit_price)}`);
    return (fill ? `${plural(fill.shares, "share")} sold at ${valueText(price, fill.price)}` : `${count(order.filled)} of ${plural(order.shares, "share")} sold`)
      + small(joined([fill && order ? `of ${count(order.shares)} ordered` : "", order ? "limit " + valueText(price, order.limit_price) : "",
        Number.isFinite(Date.parse(fill?.at)) ? clockSeconds.format(Date.parse(fill.at)) : ""]));
  }

  function decisionsPart(view) {
    const record = view.snapshot.decisions, title = "Decisions";
    if (!record) return view.detailed ? panel(title, "", absent(view, "decisions")) : "";
    const newest = record.days.find(day => day.rows.length)?.day, today = nyDay(view.now);
    const dated = day => (day === today ? "Today, " : "") + dayText(day);
    const notes = [...new Set(record.days.flatMap(day => day.rows.map(row => row.model?.note)).filter(Boolean))];
    const tally = day => joined(Object.entries(outcomes).map(([key, [, label]]) => {
      const n = day.rows.filter(row => row.outcome === key).length;
      return n ? n + " " + label.toLowerCase() : "";
    })) || plural(day.rows.length, "name");
    const dayTable = day => grid("decided", `${title}, ${dayText(day.day)}`, ["Stock", "Outcome", "Why", "Order and fill", "Live result", "Model result"],
      day.rows.map((row, i) => [row.candidate_id ?? row.ticker ?? i, strong(esc(row.ticker || "No ticker")),
        mark(...(outcomes[row.outcome] || ["missing", sentence(row.outcome)])),
        (row.reasons || []).map(reason => `<p>${esc(reason)}</p>`).join("") || (row.outcome === "traded" ? "Every check passed" : "No reason given"),
        orderResult(row), liveResult(row, day.day, view), modelResult(row.model)]));
    return panel(title, "", (record.days.map(day => day.rows.length
      ? `<details class="rse-day" data-key="${esc(day.day)}"${day.day === newest ? " open" : ""}><summary>${strong(dated(day.day))} ${tally(day)}${day.final === false ? " so far" : ""}</summary>
        ${dayTable(day)}${day.omitted ? `<p class="rse-foot">${plural(day.omitted, "more name")} did not fit.</p>` : ""}</details>`
      : `<p class="rse-day" data-key="${esc(day.day)}">${strong(dated(day.day))} ${day.final === false ? "Nothing decided yet" : "No splits to decide on"}</p>`).join("")
      || empty("No decisions recorded yet."))
      + (notes.length ? `<p class="rse-foot">What the model assumes: ${notes.map(esc).join(". ")}.</p>` : ""));
  }

  function healthPart(view) {
    const {snapshot, now, observed} = view, {health, feed = {}} = snapshot, {file, release, rehearsal} = health || {};
    const row = (key, label, [kind, state], against, detail = "") => [key, strong(esc(label)), mark(kind, state), against, detail];
    const items = health?.items || (view.detailed ? [] : [{name: "feed", label: "Announcement feed", at: feed.state_at,
      limit_seconds: feed.max_age_seconds, state: {true: "ok", false: "late"}[feed.fresh]}]);
    const rows = [row("report", "Program report", view.stale ? ["bad", "Late"] : ["good", "On time"], view.live
      ? gauge((now - observed) / REPORT_LIMIT, view.stale ? "bad" : "good", `${steady(now - observed)} of ${duration(REPORT_LIMIT)}`) : "Last one " + when(observed, now))];
    for (const item of items) {
      const state = feedState(item, view);
      rows.push(row(item.name ?? item.label, item.label || item.name, [state.kind, state.text],
        gauge(state.share, state.kind, state.old ? `<span class="rse-old">${state.note}</span>` : state.note),
        // "Received 12 s ago" was true when it was written. The age beside it is the current one.
        /\bago\b/.test(item.detail) ? "" : esc(item.detail || "")));
    }
    if (file?.limit > 0) {
      const share = file.bytes / file.limit, state = share > 1 ? ["bad", "Too large"] : share >= .75 ? ["warn", "Nearly full"] : ["good", "Fits"];
      rows.push(row("file", "Trading file size", state, gauge(share, state[0], `${size(file.bytes)} of ${size(file.limit)}`), esc(file.name || "")));
    }
    if (release) {
      const checked = Date.parse(release.checked_at), old = !Number.isFinite(checked) || global.MarketSessions?.age(checked, now) >= 2;
      rows.push(row("release", "Program version", {match: ["good", "Current"], behind: ["warn", "Behind"]}[release.state] || ["missing", "Unknown"],
        `<span class="${old ? "rse-old" : ""}">Checked ${Number.isFinite(checked) ? ago(now - checked) : "at an unknown time"}</span>`,
        joined(["Running " + esc(release.running || "unknown"), release.state === "match" ? "" : "expected " + esc(release.expected || "unknown")])));
    }
    if (health) rows.push(rehearsal ? row("rehearsal", "Last rehearsal", [rehearsal.state === "clean" ? "good" : "warn", sentence(rehearsal.state)],
      dayText(rehearsal.day), esc(rehearsal.detail || "")) : row("rehearsal", "Last rehearsal", ["none", "None yet"], ""));
    const body = grid("health", "Health", ["What", "State", "Against its limit", "Detail"], rows) + (health || !view.detailed ? "" : absent(view, "health"));
    return `<div class="rse-pair">${panel("Health", view.live ? "" : "as of " + when(observed, now), body)}${view.detailed ? panel("Scoreboard", "", scoreboardList(view)) : ""}</div>`;
  }

  function scoreboardList(view) {
    const score = view.snapshot.scoreboard;
    if (!score) return absent(view, "scoreboard");
    const {round_trips: done, target, stop} = score;
    const average = [Number.isFinite(score.average_net) ? dollars.format(score.average_net) : "", percent(score.average_net_pct)].filter(Boolean).join(" or ");
    const fired = {running: ["good", "None has fired"], paused: ["warn", "Fired. New shorts are paused"], review: ["warn", "Fired. Waiting for your review"]};
    const rows = [
      ["Round trips", value(count(done) + (target > 0 ? " of " + count(target) : "")) + (target > 0 ? meter(done / target) : "")],
      ["Result after costs", value(valueText(dollars, score.net), tone(score.net)) + small(average && average + " a trade")],
      ["Winners", done > 0 ? `${count(score.wins)} of ${count(done)}` : "None yet"],
      ["Clean in a row", count(score.clean_in_a_row)],
      ["Most per stock", valueText(wholeDollars, score.name_cap)],
      ["Stop rule", mark(...(fired[stop?.state] || ["missing", "Not in this report"])) + small(esc(stop?.reason || ""))],
      ["Next step", esc(score.next_step || "Not in this report")],
    ];
    return `<dl class="rse-score">${rows.map(([label, html]) => `<div><dt>${label}</dt><dd>${html}</dd></div>`).join("")}</dl>`;
  }

  // The whole page as HTML by part. One part that cannot be drawn says so and leaves the others standing.
  function page(snapshot, now, link = {}) {
    const bare = row => ({stale: false, voice: row.text, parts: {clock: clockPart(now, link), status: verdict(row), now: "", upcoming: "", decisions: "", health: ""}});
    if (!snapshot) return bare(link.error ? {kind: "bad", text: "The program's state can't be shown", detail: esc(link.error)}
      : link.loaded ? {kind: "missing", text: "No report yet", detail: "The program has not sent one. It will appear here by itself."}
        : {kind: "wait", text: "Loading the latest report"});
    const draw = (title, build) => {
      try { return build(); } catch { return panel(title, "", empty("This part of the report could not be shown.")); }
    };
    try {
      const view = look(snapshot, now), issues = problems(view, link);
      return {stale: view.stale, voice: issues[0]?.text || (view.stale ? "Getting the latest report" : "No problems reported"), parts: {
        clock: clockPart(now, link, view), status: statusPart(view, issues, link),
        now: draw("Open shorts", () => nowPart(view)), upcoming: draw("Next ten sessions", () => upcomingPart(view)),
        decisions: draw("Decisions", () => decisionsPart(view)), health: draw("Health", () => healthPart(view)),
      }};
    } catch {
      return bare({kind: "bad", text: "This page can't read the report", detail: "Check the broker account for open shorts. The full detail below may still help."});
    }
  }

  // Change an element to match new HTML but keep the nodes in use: open folds, focus, selected text and scroll stay.
  function patch(node, html) {
    if (!node.cloneNode) { node.innerHTML = html; return; }
    const next = node.cloneNode(false);
    next.innerHTML = html;
    merge(node, next);
  }
  function merge(node, next) {
    const before = [...node.childNodes], after = [...next.childNodes];
    after.forEach((child, i) => {
      const old = before[i];
      if (!old) node.append(child);
      else if (old.nodeName !== child.nodeName || old.dataset?.key !== child.dataset?.key) old.replaceWith(child);
      else if (old.nodeType !== 1) { if (old.data !== child.data) old.data = child.data; }
      else if (!old.isEqualNode(child)) {
        for (const {name} of [...old.attributes]) if (name !== "open" && !child.hasAttribute(name)) old.removeAttribute(name);
        for (const attribute of child.attributes) if (attribute.name !== "open") old.setAttribute(attribute.name, attribute.value);
        merge(old, child);
      }
    });
    before.slice(after.length).forEach(child => child.remove());
  }

  // One request. Resolves to the report, or to plain words about what went wrong.
  async function loadReport(signal) {
    let response, body;
    try {
      response = await fetch(pilotFeed, {cache: "no-store", signal});
      body = await response.json();
    } catch {
      return {error: signal.aborted ? "The dashboard took too long to answer."
        : response && !response.ok ? `The dashboard answered with error ${response.status}.`
          : "The dashboard could not be reached. If this lasts, reload the page to sign in again."};
    }
    if (response.status === 401 || response.status === 403) return {error: "Only the owner can see this. Sign in again if that is you."};
    if (!response.ok) return {error: body?.error || `The dashboard answered with error ${response.status}.`};
    if (body?.mode !== "live_pilot") return {error: "The dashboard sent something other than the report."};
    return {snapshot: body.snapshot, served: Date.parse(response.headers?.get("date"))};
  }

  function attachPilot(host) {
    const find = name => host.querySelector(`[data-rse-${name}]`);
    const root = find("live"), button = find("pilot-refresh"), detail = find("pilot-content"), voice = find("voice"), drawn = new Map();
    let snapshot, loaded = false, error = "", waiting = "", skew = 0, nextAt = 0, seenAt = 0, showing = false;
    let timer, request, disposed = false;
    const now = () => Date.now() + skew;

    function draw(name, node, html) {
      if (drawn.get(name) === html) return;
      patch(node, html);
      drawn.set(name, html);
    }
    function paint() {
      const {parts, stale, voice: text} = page(snapshot, now(), {error, loaded, waiting});
      for (const [name, html] of Object.entries(parts)) draw(name, host.querySelector(`[data-rse-part="${name}"]`), html);
      if (root.dataset.stale !== String(stale)) root.dataset.stale = String(stale);
      // The warning stays in view just under the dashboard's own top bar.
      if (stale) root.style?.setProperty("--rse-top", (document.querySelector?.(".topbar")?.offsetHeight || 0) + "px");
      draw("voice", voice, text);
    }
    function paintDetail() {
      let html;
      try { html = snapshot ? renderPilot(snapshot) : empty("The full detail appears with the first report."); }
      catch { html = empty("The full detail could not be shown."); }
      draw("detail", detail, html);
      detail.setAttribute("aria-busy", "false");
    }

    async function refresh(reason = "") {
      if (disposed || !host.isConnected) return;
      request?.abort();
      const mine = request = new AbortController(), sent = Date.now();
      const limit = setTimeout(() => mine.abort(), 12 * SECOND);
      nextAt = Infinity;
      waiting = reason;
      if (reason) paint();
      const answer = await loadReport(mine.signal);
      clearTimeout(limit);
      if (disposed || request !== mine) return;
      waiting = "";
      error = answer.error || "";
      if (!error) {
        snapshot = answer.snapshot;
        loaded = true;
        // Ages need a correct clock. When this computer's is clearly wrong, use the server's.
        const offset = answer.served - (sent + Date.now()) / 2;
        if (Number.isFinite(offset)) skew = Math.abs(offset) > 30 * SECOND ? offset : 0;
      }
      nextAt = Date.now() + refreshDelay(now(), !snapshot || openShorts(snapshot).count !== 0);
      paint();
      paintDetail();
    }

    function tick() {
      clearTimeout(timer);
      if (disposed || !host.isConnected) return;
      const panel = host.closest(".portfolio-panel"), clock = Date.now();
      const visible = !document.hidden && (!panel || panel.classList.contains("active"));
      // Shown again, or the computer slept or had its clock changed: ask at once.
      const back = visible && (!showing || Math.abs(clock - seenAt) > 30 * SECOND);
      showing = visible;
      seenAt = clock;
      if (back) refresh("back");
      else if (visible && clock >= nextAt) refresh();
      if (visible) paint();
      if (!document.hidden) timer = setTimeout(tick, SECOND);
    }
    button.addEventListener("click", () => refresh("asked"));
    document.addEventListener?.("visibilitychange", tick);
    tick();
    return () => {
      disposed = true;
      clearTimeout(timer);
      request?.abort();
      document.removeEventListener?.("visibilitychange", tick);
    };
  }

  function renderSnapshot(snapshot, stale) {
    const pnl = snapshot.pnl;
    const orders = [...snapshot.orders].reverse();
    const fills = [...snapshot.fills].reverse();
    const positions = snapshot.positions;
    const refOrders = new Map(orders.map(order => [order.ref, order]));
    const lastKnown = stale && !snapshot.ended;
    const marked = lastKnown ? null : pnl.marked_before_borrow;
    const metrics = `<dl class="rse-metrics">
      ${metric("Marked paper P&L", valueText(dollars, marked),
        lastKnown ? "Feed stale" : marked === null ? "A current cover mark is missing" : positions.some(row => row.mark?.source === "delayed_ask") ? "Delayed paper mark · before borrow" : "After recorded commissions · before borrow", tone(marked))}
      ${metric("Realized gross", valueText(dollars, pnl.realized_gross), "Completed share covers · before fees", tone(pnl.realized_gross))}
      ${metric("Shares short", positions.reduce((sum, row) => sum + row.shares_short, 0), positions.length + " open positions")}
      ${metric("Working orders", orders.filter(row => !terminal.has(row.state)).length, fills.length + " broker executions")}
    </dl>`;
    const events = [...snapshot.events].reverse().map(event => {
      const order = refOrders.get(event.ref);
      const label = event.kind === "order_working" && event.filled > 0
        ? "Partially filled" : eventLabels[event.kind] || String(event.kind ?? "").replaceAll("_", " ");
      const side = order?.side === "BUY" ? "Cover" : "Short";
      const quantity = Number.isSafeInteger(event.shares) ? `${event.shares} @ ${valueText(price, event.price)}`
        : event.filled ? `${event.filled} / ${order?.shares ?? "—"} filled` : "";
      return `<tr><td>${date(event.at)}</td><td><strong>${esc(event.ticker)}</strong></td>
        <td><span class="rse-event">${esc(label)}</span></td><td>${side}</td><td>${esc(quantity || "—")}</td>
        <td><code>${esc(event.ref)}</code></td></tr>`;
    });
    return metrics + `<p class="rse-note">${pnl.commission_final ? "Broker-reported commissions" : "Recorded commissions include estimates"}:
      ${valueText(price, pnl.commission)}. ${snapshot.kill_latched ? "Paper kill latch is set." : ""}</p>`
      + table("Open positions", ["Symbol", "Shares short", "Entry", "Cover mark", "Gross unrealized"],
        positions.map(row => {
          const current = row.mark_current && !lastKnown;
          const mark = row.mark;
          return `<tr><td><strong>${esc(row.ticker)}</strong></td><td>${esc(row.shares_short)}</td>
            <td>${valueText(price, row.entry_price)}</td>
            <td>${valueText(price, mark?.ask)}${mark ? `<small>${mark.source === "live_ask" ? "Live ask" : "Delayed paper ask"}
              · ${date(mark.at)}${current ? "" : " · stale"}</small>` : ""}</td>
            <td class="${tone(current ? row.unrealized_gross : null)}">${valueText(dollars, current ? row.unrealized_gross : null)}</td></tr>`;
        }), "No open short positions.")
      + paperQualityTable(snapshot.execution_quality)
      + table("Event timeline", ["Time (ET)", "Symbol", "Event", "Action", "Execution", "Order reference"],
        events, "No order events have arrived.")
      + table("Orders", ["Symbol", "Action", "Status", "Filled", "Limit", "Broker order", "Submitted (ET)"], orders.map(row => (
        `<tr><td><strong>${esc(row.ticker)}</strong></td><td>${row.side === "BUY" ? "Cover" : "Short"}</td>
          <td>${esc(states[row.state] || row.state)}</td><td>${esc(row.filled)} / ${esc(row.shares)}</td>
          <td>${valueText(price, row.limit_price)}</td><td>${esc(row.order_id ?? "—")}<small><code>${esc(row.ref)}</code></small></td>
          <td>${date(row.at)}</td></tr>`
      )), "No paper orders have arrived.")
      + table("Fills", ["Time (ET)", "Symbol", "Action", "Shares", "Price", "Commission", "Execution ID"], fills.map(row => (
        `<tr><td>${date(row.at)}</td><td><strong>${esc(row.ticker)}</strong></td><td>${row.side === "BUY" ? "Cover" : "Short"}</td>
          <td>${esc(row.shares)}</td><td>${valueText(price, row.price)}</td><td>${valueText(price, row.commission)}
            ${row.commission_source !== "broker" ? "<small>Estimate / unverified</small>" : ""}</td>
          <td><code>${esc(row.exec_id)}</code></td></tr>`
      )), "No broker-confirmed paper fills have arrived.");
  }

  function paperQualityTable(quality) {
    if (quality?.schema !== "rs_execution_quality.v1" || !quality.entry || !quality.cover) return "";
    const count = new Intl.NumberFormat("en-US", {maximumFractionDigits: 0});
    const cost = new Intl.NumberFormat("en-US", {maximumFractionDigits: 2, signDisplay: "exceptZero"});
    function benchmark(stage, filled) {
      const value = stage?.signed_cost_bps;
      const measured = stage?.measured_shares;
      const available = Number.isFinite(value) && measured > 0;
      const coverage = filled > 0
        ? `${valueText(count, measured)} of ${valueText(count, filled)} shares priced`
        : "No fills";
      return `<td class="${available ? tone(-value) : ""}">${available ? cost.format(value) + " bp" : "—"}<small>${coverage}</small></td>`;
    }
    const rows = [["Short entry", quality.entry], ["Buy to cover", quality.cover]].map(([label, side]) => (
      `<tr><th scope="row">${label}</th><td>${valueText(count, side.filled_shares)} / ${valueText(count, side.requested_shares)}</td>
        <td>${valueText(count, side.outstanding_shares)}</td>${["decision", "submit", "fill_observed"]
          .map(stage => benchmark(side.benchmarks?.[stage], side.filled_shares)).join("")}</tr>`
    ));
    return table("Paper execution quality", ["Action", "Shares filled / requested", "Outstanding shares",
      "Decision cost", "Submission cost", "Fill notification cost"], rows, "")
      + '<p class="rse-note">Costs in basis points compare each fill with the bid for short sales or the ask for covers. Positive values mean a worse price. The last column uses the quote observed when the fill notification arrived.</p>';
  }

  function attach(host) {
    if (!host || controllers.has(host)) return;
    const select = host.querySelector("[data-rse-session]");
    const status = host.querySelector("[data-rse-status]");
    const dot = host.querySelector("[data-rse-dot]");
    const content = host.querySelector("[data-rse-content]");
    const button = host.querySelector("[data-rse-refresh]");
    const paper = host.querySelector("[data-rse-paper]");
    const disposePilot = attachPilot(host);
    let timer, abort, disposed = false, cached = null, drawn = "", sessionOptions = "";

    function setStatus(text, state) {
      if (status.textContent !== text) status.textContent = text;
      dot.dataset.state = state;
    }
    function paint(error) {
      const snapshot = cached?.snapshot;
      const stale = snapshot && Date.now() - Date.parse(snapshot.observed_at) > 20_000;
      if (error) setStatus(`${error}${snapshot ? " · showing last received session" : ""}`, "stale");
      else if (!snapshot) setStatus("Waiting for a paper session", "idle");
      else if (snapshot.ended) setStatus("Paper session ended · " + date(snapshot.observed_at), "idle");
      else if (stale) setStatus("Paper feed stale · " + date(snapshot.observed_at), "stale");
      else setStatus("Paper feed current · " + date(snapshot.observed_at), "current");

      const sessions = cached?.sessions || [];
      const options = sessions.map(row => `<option value="${esc(row.session_id)}">${date(row.observed_at)}
        ${row.ended ? "· ended" : ""} · ${esc(row.session_id.slice(-6))}</option>`).join("");
      if (sessionOptions !== options && select !== document.activeElement) {
        const selection = select.value;
        select.innerHTML = '<option value="">Latest session</option>' + options;
        select.value = [...select.options].some(option => option.value === selection) ? selection : "";
        sessionOptions = options;
      }
      const display = snapshot ? renderSnapshot(snapshot, Boolean(stale || error))
        : `<p class="rse-empty">${error ? "The paper feed is unavailable." : "Paper orders, fills, and P&L will appear when the supervised paper session publishes its journal."}</p>`;
      if (display !== drawn) {
        const scrollOffsets = [...content.querySelectorAll(".rse-table")].map(node => node.scrollLeft);
        content.innerHTML = display;
        content.querySelectorAll(".rse-table").forEach((node, index) => {node.scrollLeft = scrollOffsets[index] ?? 0;});
        drawn = display;
      }
      content.setAttribute("aria-busy", "false");
    }

    async function refresh() {
      clearTimeout(timer);
      abort?.abort();
      if (!host.isConnected) { dispose(host); return; }
      const panel = host.closest(".portfolio-panel");
      if (!paper.open) return;
      if (document.hidden || (panel && !panel.classList.contains("active"))) {
        timer = setTimeout(refresh, 30_000);
        return;
      }
      const request = new AbortController();
      abort = request;
      try {
        const query = select.value ? "?session=" + encodeURIComponent(select.value) : "";
        const response = await fetch(feed + query, {cache: "no-store", signal: request.signal});
        if (!response.ok) throw new Error(response.status === 401 || response.status === 403 ? "SSI owner access required" : "Paper feed unavailable");
        const next = await response.json();
        if (next.mode !== "paper" || (next.snapshot && next.snapshot.mode !== "paper")) throw new Error("Unexpected paper feed response");
        if (disposed || abort !== request) return;
        cached = next;
        paint();
      } catch (error) {
        if (!disposed && abort === request && error.name !== "AbortError") paint(error.message);
      } finally {
        if (!disposed && abort === request && paper.open) {
          const active = cached?.snapshot && !cached.snapshot.ended;
          timer = setTimeout(refresh, active ? 5_000 : 60_000);
        }
      }
    }
    button.addEventListener("click", refresh);
    select.addEventListener("change", refresh);
    paper.addEventListener("toggle", refresh);
    controllers.set(host, () => { disposed = true; clearTimeout(timer); abort?.abort(); disposePilot(); });
    if (paper.open) refresh();
  }

  function dispose(container) {
    const host = container?.matches("[data-rs-execution]") ? container : container?.querySelector("[data-rs-execution]");
    controllers.get(host)?.();
    if (host) controllers.delete(host);
  }
  global.ReverseSplitExecutionViz = {render, attach, dispose, page, refreshDelay};
})(window);
