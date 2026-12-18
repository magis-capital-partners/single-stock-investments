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
    return `<section class="rse" data-rs-execution aria-label="Reverse-split execution">
      <section class="rse-pilot" aria-label="NY4 live pilot">
        <div class="rse-toolbar">
          <div class="rse-connection"><span class="rse-dot" data-rse-pilot-dot></span><span data-rse-pilot-status role="status">Reading the NY4 pilot report</span></div>
          <div class="rse-tools"><button type="button" data-rse-pilot-refresh>Refresh NY4 report</button></div>
        </div>
        <p class="rse-note">NY4 reports its installed method and authorization below. Backtest and Shadow never send orders.</p>
        <div data-rse-pilot-content aria-busy="true"><p class="rse-empty">Loading the live pilot.</p></div>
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

  function contractGate(title, key, snapshot) {
    const rows = snapshot.candidates.filter(row => row.identity_check);
    if (!rows.length) {
      const partial = snapshot.candidates_omitted || snapshot.candidates.some(row =>
        row.entry_deadline && !["audit_only", "expired"].includes(row.outcome));
      return gate(title, partial ? "Unknown" : "Idle",
        partial ? "Candidate checks unavailable in this report" : "No active candidate contract. Check not run.");
    }
    const ticks = ["portfolio_open", "split_open"].includes(snapshot.entry_method) && snapshot.hold_sessions === 5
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
      [blockers.join(" · "), "Watchdog " + esc(health), "Broker recovery " + recovery].filter(Boolean).join("<br>"));
  }

  function renderPilot(snapshot) {
    const {feed, ticket} = snapshot;
    const working = ticket.orders.filter(row => !terminal.has(row.state));
    const shortFills = ticket.fills.filter(fill => ticket.orders.some(order => order.ref === fill.ref && order.side === "SELL"));
    const covers = ticket.fills.filter(fill => ticket.orders.some(order => order.ref === fill.ref && order.side === "BUY"));
    const sum = (rows, field) => rows.reduce((total, row) => total + (Number.isFinite(row[field]) ? row[field] : 0), 0);
    const five = ["portfolio_open", "split_open"].includes(snapshot.entry_method) && snapshot.hold_sessions === 5;
    const holding = five && snapshot.watchdog_current && snapshot.watchdog_state === "holding" && ticket.shares_short > 0;
    const note = snapshot.entry_method === "portfolio_open" && five
      ? "<strong>NY4 · two positions sharing $10,000</strong> First observed splits use the first eligible opening after disclosure only if five sessions finish before the action. Round down to whole adjusted shares. Repeats use the split-day open. Verify by 9:25 ET and enter in the opening minute. Reserve cover days and target the last minute of session five. Partial fills can leave a remainder."
      : five ? "<strong>NY4 · split day through session five</strong> Decision before 9:25 ET. Short by limit in the first minute of adjusted trading. Entry counts as session one. Cover by limit in the last minute of session five, including early closes. Emergency exits apply. No routine 20% stop."
      : "<strong>NY4 · same-session pilot</strong> This report covers the announcement strategy with a same-day cover. It does not authorize overnight trading.";
    const pricing = five && snapshot.unknown_ssr_limit === "nbb_plus_tick"
      ? " With SSR confirmed or unknown, or a price warning, use one valid tick above the national best bid. With verified clearance and no warning, use the bid. Skip if the limit exceeds the ask or the spread exceeds 1%. No retry after rejection."
      : five && snapshot.unknown_ssr_limit === "nbb_plus_cent"
      ? " Skip confirmed restrictions. With SSR unknown or a price warning, use the national best bid plus $0.01. With verified clearance and no warning, use the bid. Never retry a rejected entry."
      : "";
    return `<p class="rse-note">${note}${pricing}</p><dl class="rse-metrics">
      ${metric("Pilot ceiling", valueText(price, snapshot.target_notional), snapshot.entry_method === "portfolio_open" ? "Score tiers · two names · five sessions" : five ? "Score tiers · one name · five sessions" : snapshot.sizing_mode === "score_bands" ? "Score tiers · one name · same day" : "One name · same-day round trip")}
      ${metric("Ready or waiting", count(feed.recent_count), `${count(feed.catalog_count)} retained research records`)}
      ${metric("Live orders", count(ticket.orders.length), `${count(working.length)} pending · ${count(ticket.fills.length)} recorded fills`)}
      ${metric("Shares short", count(ticket.shares_short), holding ? "Target cover " + date(snapshot.planned_cover_at) : ticket.broker_confirmed_flat === true ? "Broker confirmed flat" : "Awaiting broker reconciliation")}
    </dl>
    <p class="rse-note">NY4 · ${esc(snapshot.account)} · Client ${count(snapshot.client_id)} · Session ${esc(snapshot.session_day)}</p>
    <ol class="rse-gates" aria-label="Entry checks at the time of the NY4 report">
      ${gate("Announcement feed", feed.fresh === true ? "Fresh" : "Waiting",
        five ? "Split day only · 9:30 to before 9:31 ET" : snapshot.entry_cutoff_et ? `Latest new entry ${esc(snapshot.entry_cutoff_et)} ET, earlier on shortened sessions` :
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
        <td>${row.outcome === "audit_only" ? "No entry window" : date(row.entry_deadline)}<small>${row.window === "portfolio_open" ? (row.entry_route === "first" ? "First disclosure opening" : "Adjusted opening minute") : row.window === "split_open" ? "Adjusted opening minute" : row.window === "next_session" ? "Next-session window" : row.window === "premarket" ? "Opening window" : ""}</small></td>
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

  function attachPilot(host) {
    const button = host.querySelector("[data-rse-pilot-refresh]");
    const status = host.querySelector("[data-rse-pilot-status]");
    const dot = host.querySelector("[data-rse-pilot-dot]");
    const content = host.querySelector("[data-rse-pilot-content]");
    let timer, abort, snapshot, lastDraw, disposed = false;
    async function refresh() {
      clearTimeout(timer);
      if (disposed || !host.isConnected) return;
      const panel = host.closest(".portfolio-panel");
      if (document.hidden || (panel && !panel.classList.contains("active"))) {
        timer = setTimeout(refresh, 30_000);
        return;
      }
      abort?.abort();
      const request = new AbortController();
      abort = request;
      let error;
      try {
        const response = await fetch(pilotFeed, {cache: "no-store", signal: request.signal});
        if (!response.ok) throw new Error(response.status === 401 || response.status === 403
          ? "SSI owner access required" : "NY4 report unavailable");
        const next = await response.json();
        if (next.mode !== "live_pilot") throw new Error("Unexpected pilot report");
        if (disposed || abort !== request) return;
        snapshot = next.snapshot;
      } catch (failure) {
        if (disposed || abort !== request || failure.name === "AbortError") return;
        error = failure.message;
      }
      const stale = snapshot && Date.now() - Date.parse(snapshot.observed_at) > 120_000;
      const stamp = snapshot ? " · checked " + date(snapshot.observed_at) : "";
      status.textContent = error ? error + stamp : !snapshot ? "Awaiting NY4 report"
        : stale ? "Last NY4 report" + stamp : (snapshot.armed ? "Live pilot armed" : "Live pilot disarmed") + stamp;
      dot.dataset.state = error || stale ? "stale" : snapshot && snapshot.armed ? "current" : "idle";
      const display = snapshot ? renderPilot(snapshot)
        : '<p class="rse-empty">A dated NY4 report will show the arm, evidence, and live ticket status here.</p>';
      if (display !== lastDraw) { content.innerHTML = display; lastDraw = display; }
      content.setAttribute("aria-busy", "false");
      timer = setTimeout(refresh, 30_000);
    }
    button.addEventListener("click", refresh);
    refresh();
    return () => { disposed = true; clearTimeout(timer); abort?.abort(); };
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
  global.ReverseSplitExecutionViz = {render, attach, dispose};
})(window);
