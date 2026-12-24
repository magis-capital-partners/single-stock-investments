#!/usr/bin/env python3
"""Write dashboard/data/feed_status.json for the operator tabs.

Display catalog only. Lanes and P6 feeds stay in graph_sources.json. This
script does not add feeds to that registry and it does not dispatch heals.
The supervisor remains the only thing that retries a lane.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from criticality_universe import US_SYMBOLS, us_close
from market_sessions import completed_session, is_session

SESSION_CLOCKS = {
    "spx-surface": "session_date",
    "vol-metrics": "session_date",
    "capitulation": "as_of",
    "technical-summary": "market_context.internal.as_of",
    "warrants": "quote_date",
    "spac-tracker": "health.prices.session",
    "criticality": "by_symbol.*.as_of",
    "market-risk": "by_symbol.*.as_of",
}


def session_status(stamp, moment):
    try:
        day = str(stamp)[:10]
        expected = completed_session(moment, delay_minutes=20)
        if not is_session(day) or day > expected:
            return "unreadable"
        return "fresh" if day == expected else "stale"
    except (TypeError, ValueError):
        return "unreadable"


ROOT = Path(__file__).resolve().parents[2]
OUT_REL = Path("dashboard/data/feed_status.json")
GRAPH_REL = Path("_system/graph/graph_sources.json")
RECEIPTS_REL = Path("_system/data/lane_receipts")
SUPERVISOR_REL = Path("_system/data/repository_health_supervisor.json")

# Must match supervise_repository_health.P6_FEED_LANES. A feed heals through
# that lane, so the page names the same owner the supervisor already uses.
FEED_LANES = {
    "criticality_summary": "data-pipeline-technicals",
    "technical_summary": "data-pipeline-technicals",
    "vol_metrics": "data-pipeline-technicals",
    "spx_surface": "data-pipeline-technicals",
    # Discovery repairs issuer terms as well as prices. The close job only
    # updates observations, so structural failures still go to discovery.
    "warrant_monitor": "data-pipeline-warrant-discover",
    "separations": "data-pipeline-separation-discover",
    "buyback_radar": "data-pipeline-buyback-radar",
    "desk_briefs": "data-pipeline-intake-full",
    "reverse_splits": "data-pipeline-reverse-splits",
    "short_alpha": "data-pipeline-intake-full",
    "special_situations": "data-pipeline-intake-full",
    "market_risk_components_committed": "market-risk",
    "podcast_catalog": "data-pipeline-intake-full",
    "capitulation_daily": "data-pipeline-technicals",
}

LABELS = {
    "missing": "Missing file",
    "unreadable": "Unreadable stamp",
    "stale": "Stale",
    "fresh": "Fresh",
    "degraded": "Review required",
    "empty": "Current, no actionable rows",
    "api": "Check observation dates",
    "unauthorized": "Private snapshot unavailable",
}

# Windows below are the producer cadence plus a grace period, matching
# dashboard/ui-format.js FEED_MAX_AGE_HOURS where that table already exists.
# File feeds registered in graph_sources data_feeds take their max age from
# that registry instead. Everything else uses the owning lane's freshness_hours.
_FLEX = (
    "Wait for the next Flex report. This page does not read the Gateway."
)
_SPX = (
    "When the snapshot is stopped, unknown, or older than its cadence, "
    "spx-0dte owns the next action. This page does not probe the Gateway."
)
_LS = (
    "When the snapshot is stopped, unknown, or older than its cadence, "
    "ls-algo owns the next action. This page does not probe the Gateway."
)
_INTAKE = "Nightly intake republishes this surface. This page does not dispatch that job."

# hash is the operator route. One hash may have several rows.
SURFACES: list[dict] = [
    {"id": "atlas", "label": "Data Atlas · registry publication", "hash": "#/atlas",
     "lane": "deploy", "kind": "file", "path": "dashboard/data/feed_status.json",
     "stamp_fields": ["generated_at"], "max_age_hours": 54,
     "healer": "Check the Pages publication and its source registry build."},
    {"id":"buyback-radar","label":"Buyback Radar","hash":"#/research/coverage",
     "lane":"data-pipeline-buyback-radar","kind":"file","data_feed":"buyback_radar",
     "path":"dashboard/data/buyback_manifest.json","stamp_fields":["generated_at"],
     "healer":"Data Pipeline daily buyback refresh; repair with heal-buyback-radar"},
    {
        "id": "portfolio",
        "label": "Portfolio",
        "hash": "#/portfolio/all/positions",
        "lane": "deploy",
        "kind": "api",
        "api": "/api/v2/portfolio/book",
        "stamp_field": "snapshot.as_of",
        "max_age_hours": 100,
        "healer": _FLEX,
    },
    {
        "id": "spx-0dte",
        "label": "SPX 0DTE",
        "hash": "#/strategies/spx-0dte/overview",
        "lane": "data-pipeline-technicals",
        "kind": "api",
        "api": "/api/v2/portfolio/strategies?producer=spx_0dte",
        "stamp_field": "as_of",
        "max_age_hours": 100,
        "healer": _SPX,
    },
    {
        "id": "spx-surface",
        "label": "SPX surface",
        "hash": "#/strategies/spx-0dte/overview",
        "lane": "data-pipeline-technicals",
        "kind": "file",
        "data_feed": "spx_surface",
    },
    {
        "id": "ls-algo",
        "label": "LS Algo",
        "hash": "#/strategies/ls-algo/overview",
        "lane": "ls-algo",
        "kind": "api",
        "api": "/api/v2/portfolio/strategies?producer=ls_risk",
        "stamp_field": "as_of",
        "max_age_hours": 100,
        "healer": _LS,
    },
    {
        "id": "darwin",
        "label": "Darwin Covered Call",
        "hash": "#/strategies/darwin/overview",
        "lane": "darwin-covered-call",
        "kind": "file",
        "path": "dashboard/data/darwin_cc.json",
        "stamp_fields": ["generated_at"],
        "max_age_hours": 96,
        "healer": (
            "Darwin checks dated Nasdaq chains during the session and can use Polygon snapshots. "
            "It retains the last release if fewer than 80% of names score or earnings coverage is incomplete."
        ),
    },
    {
        "id": "coverage",
        "label": "Coverage",
        "hash": "#/research/coverage",
        "lane": "data-pipeline-intake-full",
        "kind": "file",
        "path": "dashboard/data/core.json",
        "stamp_fields": ["generated_at"],
        "healer": _INTAKE,
    },
    {
        "id": "technical-summary",
        "label": "Technical summary",
        "hash": "#/research/coverage",
        "lane": "data-pipeline-technicals",
        "kind": "file",
        "data_feed": "technical_summary",
    },
    {
        "id": "compounder-measures",
        "label": "Compounder measures",
        "hash": "#/research/compounders",
        "lane": "compounder-desk",
        "kind": "file",
        "path": "dashboard/data/compounder_measures.json",
        "stamp_fields": ["generated_at"],
        "healer": (
            "Run compounder_measures.py --collect. It keeps the last file when fewer than 80% of companies, "
            "or fewer than 25 SEC filers, could be read."
        ),
    },
    {
        "id": "financial-changes",
        "label": "Financial changes",
        "hash": "#/research/changes",
        "lane": "stock-financial-research",
        "kind": "api",
        "api": "/api/v1/research/data?view=changes",
        "stamp_field": "as_of",
        "healer": "Check the last verified stock financial release and its filing coverage.",
    },
    {
        "id": "valuation",
        "label": "Valuations",
        "hash": "#/research/valuation",
        "lane": "autonomous-compounder-irrs",
        "kind": "file",
        "path": "dashboard/data/core.json",
        "stamp_fields": ["calculation_as_of"],
        "healer": "Check the daily shared forecasts, then inspect listing, filing and model gaps in Valuations.",
    },
    {
        "id": "ideas-inbox",
        "label": "Ideas inbox",
        "hash": "#/ideas/all",
        "lane": "data-pipeline-intake-full",
        "kind": "file",
        "path": "dashboard/data/core.json",
        "stamp_fields": ["generated_at"],
        "healer": _INTAKE,
    },
    {
        "id": "short-alpha",
        "label": "Shorts",
        "hash": "#/ideas/short-alpha",
        "lane": "data-pipeline-intake-full",
        "kind": "file",
        "data_feed": "short_alpha",
        "path": "dashboard/data/short_alpha.json",
        "stamp_fields": ["generated_at", "as_of"],
        "healer": _INTAKE,
    },
    {
        "id": "reverse-splits",
        "label": "Reverse splits",
        "hash": "#/ideas/short-alpha",
        "lane": "data-pipeline-reverse-splits",
        "kind": "file",
        "data_feed": "reverse_splits",
    },
    {
        "id": "desk-briefs",
        "label": "Desk briefs",
        "hash": "#/ideas/all",
        "lane": "data-pipeline-intake-full",
        "kind": "file",
        "data_feed": "desk_briefs",
    },
    {
        "id": "warrants",
        "label": "Warrant contracts",
        "hash": "#/ideas/warrant-contracts",
        "lane": "data-pipeline-warrant-discover",
        "kind": "file",
        "data_feed": "warrant_monitor",
    },
    {
        "id": "separations",
        "label": "Separations",
        "hash": "#/ideas/situations/split-offs",
        "lane": "data-pipeline-separation-discover",
        "kind": "file",
        "data_feed": "separations",
    },
    {
        "id": "special-situations",
        "label": "Special Situations",
        "hash": "#/ideas/situations",
        "lane": "data-pipeline-intake-full",
        "kind": "file",
        "data_feed": "special_situations",
        "path": "dashboard/data/special_situations.json",
        "stamp_fields": ["generated_at"],
        "healer": "python _system/scripts/build_special_situations.py",
    },
    {
        "id": "spac-tracker",
        "label": "SPAC tracker",
        "hash": "#/ideas/spac-tracker",
        "lane": "market-close",
        "kind": "file",
        "path": "dashboard/data/spac_tracker.json",
        "stamp_fields": ["generated_at"],
        "max_age_hours": 96,
        "healer": "python -m spac.refresh daily",
    },
    {
        "id": "nol",
        "label": "NOL screen",
        "hash": "#/ideas/nol",
        "lane": "data-pipeline-intake-full",
        "kind": "file",
        "path": "dashboard/data/core.json",
        "stamp_fields": ["generated_at"],
        "embedded_key": "nol_screener",
        "actionable_flag": "is_actionable",
        "healer": _INTAKE,
    },
    {
        "id": "banks",
        "label": "Advantaged banks",
        "hash": "#/ideas/banks",
        "lane": "data-pipeline-intake-full",
        "kind": "file",
        "path": "dashboard/data/core.json",
        "stamp_fields": ["generated_at"],
        "embedded_key": "advantaged_banks_screener",
        "actionable_flag": "is_low_cost",
        "healer": _INTAKE,
    },
    {
        "id": "rock",
        "label": "Aggregates",
        "hash": "#/ideas/rock",
        "lane": "aggregates-screener",
        "kind": "file",
        "path": "dashboard/data/rock_aggregates_screener.json",
        "stamp_fields": ["generated_at"],
        "actionable_flag": None,
        "healer": "Aggregates Screener daily source refresh; repair with heal-aggregates",
    },
    {
        "id": "insights-events",
        "label": "Signals and synthesis",
        "hash": "#/insights/overview",
        "lane": "data-pipeline-intake-full",
        "kind": "file",
        "path": "dashboard/data/insights/events.json",
        "stamp_fields": ["generated_at"],
        "healer": _INTAKE,
    },
    {
        "id": "managers-13f",
        "label": "13F managers",
        "hash": "#/insights/investors/directory",
        "lane": "data-pipeline-thirteen-f",
        "kind": "file",
        "path": "dashboard/data/fund_holdings_summary.json",
        "stamp_fields": ["generated_at"],
        "max_age_hours": 54,
        "healer": (
            "The 13:29 UTC data-pipeline thirteen-f job refreshes filings. "
            "This page does not dispatch that job."
        ),
    },
    {
        "id": "activist",
        "label": "Activism",
        "hash": "#/insights/activism",
        "lane": "data-pipeline-activist",
        "kind": "file",
        "path": "dashboard/data/activist_feed.json",
        "stamp_fields": ["last_scan", "generated_at"],
        "max_age_hours": 48,
        "healer": (
            "The activist scan is the 06:00 UTC data-pipeline job. "
            "This page does not dispatch that job."
        ),
    },
    {
        "id": "data-health",
        "label": "Data status",
        "hash": "#/data-status",
        "lane": "data-pipeline-intake-full",
        "kind": "file",
        "path": "dashboard/data/insights/manifest.json",
        "stamp_fields": ["generated_at"],
        "healer": (
            "This table is written with the dashboard build. "
            "It does not dispatch refreshes."
        ),
    },
    {
        "id": "letters",
        "label": "Letters",
        "hash": "#/insights/letters",
        "lane": "letters",
        "kind": "file",
        "path": "dashboard/data/insights/letters.json",
        "stamp_fields": ["generated_at"],
        "healer": "Letter backfill republishes the letters shard.",
    },
    {
        "id": "podcasts",
        "label": "Podcasts",
        "hash": "#/insights/podcasts",
        "lane": "data-pipeline-intake-full",
        "kind": "file",
        "data_feed": "podcast_catalog",
    },
    {
        "id": "videos",
        "label": "Videos",
        "hash": "#/insights/videos",
        "lane": "data-pipeline-intake-full",
        "kind": "file",
        "path": "dashboard/data/insights/videos.json",
        "stamp_fields": ["generated_at"],
        "healer": _INTAKE,
    },
    {
        "id": "inflections",
        "label": "Inflections",
        "hash": "#/insights/inflections",
        "lane": "data-pipeline-intake-full",
        "kind": "file",
        "path": "dashboard/data/kpi_trends.json",
        "stamp_fields": ["generated_at"],
        "healer": _INTAKE,
    },
    {
        "id": "index-watch",
        "label": "Index Watch",
        "hash": "#/insights/index-watch",
        "lane": "data-pipeline-intake-full",
        "kind": "file",
        "path": "dashboard/data/index_membership.json",
        "stamp_fields": ["generated", "generated_at"],
        "healer": (
            "Index membership is rebuilt by nightly intake "
            "(insights, activist, and full profiles). This page does not run that job."
        ),
    },
    {
        "id": "consensus",
        "label": "Consensus",
        "hash": "#/insights/investors/signals",
        "lane": "data-pipeline-intake-full",
        "kind": "file",
        "path": "dashboard/data/insights/consensus.json",
        "stamp_fields": ["generated_at"],
        "healer": _INTAKE,
    },
    {
        "id": "funds",
        "label": "Funds",
        "hash": "#/insights/funds",
        "lane": "data-pipeline-intake-full",
        "kind": "file",
        "path": "dashboard/data/insights/registry.json",
        "stamp_fields": ["generated_at"],
        "healer": _INTAKE,
    },
    {
        "id": "documents",
        "label": "PDF library",
        "hash": "#/insights/documents",
        "lane": "data-pipeline-intake-full",
        "kind": "file",
        "path": "dashboard/data/document_catalog.json",
        "stamp_fields": ["generated_at"],
        "healer": _INTAKE,
    },
    {
        "id": "memory",
        "label": "Research memory",
        "hash": "#/insights/memory",
        "lane": "data-pipeline-intake-full",
        "kind": "file",
        "path": "dashboard/data/research_memory.json",
        "stamp_fields": ["generated_at"],
        "healer": _INTAKE,
    },
    {
        "id": "market-risk",
        "label": "Market Risk",
        "hash": "#/market-risk",
        "lane": "market-risk",
        "kind": "api",
        "api": "/api/v1/market-risk/latest",
        "stamp_field": "generated_at",
        "healer": (
            "Live readings come from /api/v1/market-risk/latest. "
            "The committed fallback is market_risk_components.json."
        ),
    },
    {
        "id": "market-risk-components",
        "label": "Market risk components",
        "hash": "#/market-risk",
        "lane": "market-risk",
        "kind": "file",
        "data_feed": "market_risk_components_committed",
    },
    {
        "id": "criticality",
        "label": "Criticality summary",
        "hash": "#/market-risk",
        "lane": "data-pipeline-technicals",
        "kind": "file",
        "data_feed": "criticality_summary",
    },
    {
        "id": "vol-metrics",
        "label": "Volatility metrics",
        "hash": "#/market-risk",
        "lane": "data-pipeline-technicals",
        "kind": "file",
        "data_feed": "vol_metrics",
    },
    {
        "id": "capitulation",
        "label": "Capitulation",
        "hash": "#/market-risk",
        "lane": "data-pipeline-technicals",
        "kind": "file",
        "data_feed": "capitulation_daily",
    },
]

# Workspaces added after the original operator catalog. These use the existing
# owning lanes; this display registry never creates a collector or dispatcher.
SURFACES.extend([
    {"id":"reverse-split-strategy","label":"Reverse-split short research","hash":"#/strategies/reverse-split/overview",
     "lane":"data-pipeline-reverse-splits","kind":"file","path":"dashboard/data/reverse_split_strategy/summary.json",
     "stamp_fields":["as_of"],"max_age_hours":87600,"healer":"Frozen historical study. Reconcile all scenario hashes and cash flows before replacing this publication; no live execution authority."},
    {"id":"compounders","label":"Quality compounders","hash":"#/research/compounders",
     "lane":"valuation","kind":"file","path":"dashboard/data/compounders.json","stamp_fields":["as_of"],
     "max_age_hours":240,"healer":"Maintain the shared company roster and verify company valuation evidence."},
    {"id":"serial-acquirers","label":"Serial acquirers","hash":"#/research/serial-acquirers",
     "lane":"valuation","kind":"file","path":"dashboard/data/serial_acquirers.json",
     "stamp_fields":["source_updated","as_of"],"max_age_hours":240,
     "healer":"Reconcile the public M&A tracker with the maintained serial-acquirer roster and rebuild the dashboard lists."},
    {"id":"systematic-shorts","label":"Systematic Shorts","hash":"#/strategies/systematic-shorts/overview",
     "lane":"data-pipeline-reverse-splits","kind":"file","path":"dashboard/data/third_plus_study.json",
     "stamp_fields":["market_through"],"max_age_hours":87600,"healer":"Frozen study. Check the market cutoff and point-in-time input coverage."},
    {"id":"biotech-quant","label":"Biotech Quant","hash":"#/strategies/biotech-quant/overview",
     "lane":"data-pipeline-intake-full","kind":"file","path":"dashboard/data/biotech_quant.json",
     "stamp_fields":["as_of","generated_at"],"max_age_hours":240,"healer":"Nightly intake checks issuer filings, closing prices, clinical sponsors and published short interest. Unverified companies stay unscored."},
    {"id":"context","label":"Portfolio context","hash":"#/insights/context",
     "lane":"data-pipeline-world-model","kind":"file","path":"dashboard/data/world_model.json",
     "stamp_fields":["generated_at","as_of"],"max_age_hours":240,"healer":"Weekly refreshes check filings, Census series and market prices. Manual assumptions need a dated review. Threshold failures stay visible."},
    {"id":"irr-readiness","label":"IRR evidence readiness","hash":"#/research/valuation",
     "lane":"valuation","kind":"file","path":"dashboard/data/irr_readiness.json",
     "stamp_fields":["as_of","generated_at"],"max_age_hours":56,"healer":"Reconcile canonical price/model fields and complete source-backed valuation requirements."},
])


def surface_specs() -> list[dict]:
    return [dict(row) for row in SURFACES]


def nav_hashes(html: str) -> list[str]:
    """Primary and workspace subnav hashes, in document order, de-duplicated."""
    found: list[str] = []
    seen: set[str] = set()
    for tag in re.findall(r"<a\b[^>]*>", html):
        if not re.search(r'class="[^"]*\bview-tab\b', tag):
            continue
        match = re.search(r'href="(#/[^"]+)"', tag)
        if not match or match.group(1) in seen:
            continue
        seen.add(match.group(1))
        found.append(match.group(1))
    return found


def parse_stamp(value) -> datetime | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def classify_feed(
    exists: bool,
    stamp,
    max_age_hours,
    now: datetime | None = None,
    *,
    empty: bool = False,
) -> str:
    """missing, unreadable, and stale are three different states.

    A fresh file with nothing actionable is empty. A live API row is not
    classified here; the browser does that from the payload it actually loaded.
    """
    if not exists:
        return "missing"
    try:
        limit = None if max_age_hours is None else float(max_age_hours)
    except (TypeError, ValueError):
        return "unreadable"
    if limit is None or limit <= 0:
        return "unreadable"
    parsed = parse_stamp(stamp)
    if parsed is None:
        return "unreadable"
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    age_hours = (moment - parsed).total_seconds() / 3600.0
    if age_hours < -5/60:
        return "unreadable"
    if age_hours > limit:
        return "stale"
    if empty:
        return "empty"
    return "fresh"


def feed_label(status: str) -> str:
    return LABELS.get(status, "Unknown")


def _load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _dig(doc, path: str):
    current = doc
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    if isinstance(current, (dict, list)) or current is None:
        return None
    return current


def _first_stamp(doc, fields: list[str]):
    for field in fields:
        value = _dig(doc, field)
        if parse_stamp(value) is not None:
            return value
    for field in fields:
        value = _dig(doc, field)
        if value not in (None, ""):
            return value
    return None


def _embedded_counts(doc, key: str, flag: str | None) -> tuple[bool, int]:
    """Return (published, actionable_count). Unpublished means the key is absent."""
    if not isinstance(doc, dict) or not isinstance(doc.get(key), dict):
        return False, 0
    block = doc[key]
    rows = block.get("rows") if isinstance(block.get("rows"), list) else []
    if flag:
        count = block.get("actionable_count")
        if isinstance(count, int):
            return True, count
        return True, sum(1 for row in rows if isinstance(row, dict) and row.get(flag))
    return True, len(rows)


def _lane_names(config: dict) -> dict[str, dict]:
    return {
        str(lane.get("name")): lane
        for lane in (config.get("lanes") or [])
        if isinstance(lane, dict) and lane.get("name")
    }


def _open_issue_lanes(state: dict) -> set[str]:
    found: set[str] = set()
    issues = state.get("issues") or {}
    rows = issues.values() if isinstance(issues, dict) else issues if isinstance(issues, list) else []
    for issue in rows:
        if not isinstance(issue, dict) or issue.get("state") != "open":
            continue
        lanes = issue.get("lanes") or {}
        if isinstance(lanes, dict):
            found.update(str(name) for name in lanes)
    return found


def _supervisor_clause(lane: str, lane_state: dict, open_lanes: set[str]) -> str:
    if lane in open_lanes or lane_state.get("persistent") or lane_state.get("held"):
        return "A lane-failure issue is open."
    if lane_state.get("stale"):
        return "The supervisor will retry this lane, at most three times a day."
    return ""


def _resolve_source(spec: dict, feeds: dict) -> dict:
    """Fill path, stamp fields, max age, and healer from data_feeds when registered."""
    resolved = dict(spec)
    feed_id = spec.get("data_feed")
    feed = feeds.get(feed_id) if feed_id else None
    if isinstance(feed, dict):
        resolved["path"] = feed.get("path") or resolved.get("path")
        stamp = feed.get("stamp_field") or "generated_at"
        resolved["stamp_fields"] = [stamp]
        resolved["max_age_hours"] = feed.get("max_age_hours")
        resolved["healer"] = feed.get("healer") or resolved.get("healer") or ""
        resolved["lane"] = FEED_LANES.get(feed_id) or resolved.get("lane")
    return resolved


def evidence_detail(surface, doc, coverage):
    """Explain which checks need evidence without changing the health gate."""
    if surface=="context":
        counts=(doc.get("strip") or {}).get("counts") or {}
        if "stale" in counts and "fail" in counts:
            return (f'{counts["stale"]} stale · {counts["fail"]} outside thresholds · '
                    f'{counts.get("unchecked",0)} unchecked · {counts.get("pass",0)} passed')
    if surface=="darwin" and coverage:
        label=doc.get("quote_source") or "Source unavailable"
        return f'{coverage["complete_rows"]}/{coverage["total_rows"]} scored · {label}'
    if surface=="biotech-quant" and coverage:
        count=coverage["complete_rows"]
        active=sum(1 for f in coverage.get("factors",[]) if f.get("status")=="current")
        return (f'{count}/{coverage["total_rows"]} scored · {active}/{len(coverage.get("factors",[]))} '
                'factors with current data')
    if surface=="buyback-radar" and coverage:
        reasons=coverage.get("missing_by_field") or {}
        overdue=reasons.get("share_observation_overdue",0)
        excluded=coverage.get("excluded_rows",0)
        other=max(0,coverage["incomplete_rows"]-overdue-excluded)
        return (f'{coverage["complete_rows"]}/{coverage["total_rows"]} verified · {overdue} overdue · '
                f'{other} need evidence or review · {excluded} excluded')
    return None


def build_feed_status(root: Path | None = None, now: datetime | None = None, *, dashboard: Path | None = None) -> dict:
    root = root or ROOT
    moment = now or datetime.now(timezone.utc)
    config = _load_json(root / GRAPH_REL) or {}
    lanes = _lane_names(config)
    feeds = config.get("data_feeds") or {}
    if not isinstance(feeds, dict):
        feeds = {}
    supervisor = _load_json(root / SUPERVISOR_REL) or {}
    supervisor_lanes = supervisor.get("lanes") if isinstance(supervisor.get("lanes"), dict) else {}
    open_lanes = _open_issue_lanes(supervisor)
    cache: dict[str, object] = {}
    from dashboard_data_coverage import surface_coverage

    def load_rel(rel: str):
        if rel not in cache:
            path = dashboard / rel.removeprefix("dashboard/") if dashboard and rel.startswith("dashboard/") else root / rel
            doc = _load_json(path)
            if isinstance(doc, dict) and doc.get("private_snapshot"):
                from private_dashboard_assets import read_resolved_json
                try:
                    doc, _ = read_resolved_json(dashboard or root / "dashboard", rel.removeprefix("dashboard/"))
                except (RuntimeError, ValueError, OSError):
                    doc = {"private_snapshot": True}
            cache[rel] = doc
        return cache[rel]

    surfaces = []
    for spec in SURFACES:
        resolved = _resolve_source(spec, feeds)
        review = {}
        session_field = SESSION_CLOCKS.get(spec["id"])
        if session_field:
            resolved["stamp_fields"] = [session_field]
        lane = str(resolved.get("lane") or "")
        lane_row = lanes.get(lane) or {}
        max_age = resolved.get("max_age_hours")
        if max_age is None:
            max_age = lane_row.get("freshness_hours") or 54
        healer = str(resolved.get("healer") or "")
        kind = resolved.get("kind") or "file"
        stamp = None
        exists = False
        empty = False
        artifact = resolved.get("path")
        if spec["id"] == "podcasts":
            # The graph catalog tracks the upstream mirror. This surface serves
            # the podcast shard, which can be published independently of it.
            artifact="dashboard/data/insights/podcasts.json"
            resolved["stamp_fields"]=["generated_at"]
        # Prefer standalone screen publications. A recent core build cannot
        # establish that embedded financial facts were themselves refreshed.
        standalone = {"nol":"nol_screener", "banks":"advantaged_banks_screener"}.get(spec["id"])
        if standalone and load_rel(f"dashboard/data/{standalone}.json") is not None:
            artifact=f"dashboard/data/{standalone}.json"
            resolved.pop("embedded_key", None)
            resolved["stamp_fields"]=["generated_at","built_at","as_of"]
        doc = None
        if kind == "api":
            exists = True
            status = "api"
        else:
            # The atlas reads this very registry. Its build time is distinct
            # from (and never substituted for) the source clocks below.
            if spec["id"] == "atlas":
                doc = {"generated_at": moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
            else:
                doc = load_rel(artifact) if artifact else None
            exists = doc is not None
            if exists and resolved.get("embedded_key"):
                published, actionable = _embedded_counts(
                    doc, resolved["embedded_key"], resolved.get("actionable_flag")
                )
                if not published:
                    exists = False
                else:
                    empty = actionable == 0
            if exists:
                stamp = _first_stamp(doc, list(resolved.get("stamp_fields") or ["generated_at"]))
            if spec["id"] == "valuation" and isinstance(doc, dict):
                # The core build clock can move without a single repriced stock.
                dates = [((row.get("valuation_decision") or {}).get("dates") or {}).get("calculation_as_of")
                         for row in doc.get("tickers") or [] if isinstance(row, dict)]
                stamp = max((day for day in dates if day), default=None)
            if spec["id"] == "warrants" and isinstance(doc, dict):
                resolved["stamp_fields"] = ["quote_date"]
                dates = [((row.get("market") or {}).get(role) or {}).get("quote_date")
                         for row in doc.get("rows") or [] if row.get("lifecycle") == "active"
                         for role in ("common", "warrant")]
                stamp = min(dates) if dates and all(dates) else None
            if spec["id"] == "spac-tracker" and isinstance(doc, dict):
                resolved["stamp_fields"] = ["health.prices.session"]
                stamp = ((doc.get("health") or {}).get("prices") or {}).get("session")
            if spec["id"] == "criticality" and isinstance(doc, dict):
                stamp = us_close(doc)
            status = classify_feed(exists, stamp, max_age, moment, empty=empty and exists)
            if session_field and exists:
                status = session_status(stamp, moment)
            if spec["id"] in {"compounders", "serial-acquirers"} and exists and stamp:
                from check_roster_sources import json_digest
                receipt = (load_rel("dashboard/data/roster_review.json") or {}).get(spec["id"]) or {}
                if receipt.get("checked_at"):
                    check = classify_feed(True, receipt["checked_at"], max_age, moment)
                    matches = (receipt.get("matches") is True and receipt.get("version") == stamp
                               and receipt.get("published_sha256") == json_digest(doc))
                    note = "Listing review needed"
                    if matches:
                        note = f'{receipt["count"]} listings match'
                        if spec["id"] == "compounders" and status == "stale":
                            note += " · Owner review due"
                    status = check if matches else "degraded"
                    review = {"clock": "roster", "reviewed_at": receipt["checked_at"], "detail": note}
            if isinstance(doc,dict) and doc.get("private_snapshot"):
                status="unauthorized"
        if spec["id"] == "spac-tracker" and status == "fresh":
            health = doc.get("health") or {}
            prices = health.get("prices") or {}
            if not prices.get("responses") or health.get("edgar_errors") or prices.get("errors") or prices.get("options_errors"):
                status = "degraded"
        if spec["id"] == "context" and status == "fresh" and (doc.get("strip") or {}).get("label") == "broken":
            status = "degraded"
        if spec.get('id')=='rock' and exists and status in {'fresh','empty'} and (doc.get('coverage') or {}).get('failures'):
            status='degraded'
        if resolved.get("data_feed")=="buyback_radar" and exists and status in {"fresh","empty"} and doc.get("health")!="healthy":
            status="degraded"
        coverage = surface_coverage(resolved["id"], doc) if isinstance(doc,dict) else None
        if coverage and resolved["id"] in {"buyback-radar", "biotech-quant"}:
            if status == "fresh" and coverage.get("incomplete_rows"):
                status = "degraded"
        detail=evidence_detail(resolved["id"],doc,coverage) if isinstance(doc,dict) else None
        if detail:
            review["detail"] = detail
        receipt_path = root / RECEIPTS_REL / f"{lane}.json"
        receipt = _load_json(receipt_path) if receipt_path.is_file() else None
        receipt_at = receipt.get("last_success_at") if isinstance(receipt, dict) else None
        latest = (receipt.get("latest") or {}) if isinstance(receipt, dict) else {}
        lane_state = supervisor_lanes.get(lane) if isinstance(supervisor_lanes.get(lane), dict) else {}
        clause = _supervisor_clause(lane, lane_state, open_lanes)
        next_action = healer if not clause else f"{healer} {clause}".strip()
        surfaces.append({
            "id": resolved["id"],
            "label": resolved.get("label") or resolved["id"],
            "hash": resolved.get("hash"),
            "kind": kind,
            "api": resolved.get("api"),
            "artifact": artifact,
            "stamp_field": (resolved.get("stamp_fields") or [resolved.get("stamp_field")])[0],
            "stamp": None if stamp is None else str(stamp),
            "max_age_hours": None if max_age is None else float(max_age),
            "exists": bool(exists) if kind != "api" else True,
            "status": status,
            "label_text": feed_label(status),
            "lane": lane,
            "lane_receipt_at": receipt_at,
            **({"lane_run": {"job": receipt.get("job"), "step": receipt.get("work_step"),
                             "id": latest.get("run_id"), "at": latest.get("at"),
                             "outcome": latest.get("outcome")}} if latest else {}),
            **review,
            **({"clock": "us_close"} if session_field else {}),
            **({"required_symbols": US_SYMBOLS} if spec["id"] == "market-risk" else {}),
            "healer": healer,
            "next_action": next_action,
            "coverage": coverage,
        })
    return {
        "schema_version": "1",
        "generated_at": moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "surfaces": surfaces,
    }


def write_feed_status(root: Path | None = None, now: datetime | None = None, *, dashboard: Path | None = None) -> Path:
    root = root or ROOT
    payload = build_feed_status(root, now, dashboard=dashboard)
    path = dashboard / "data/feed_status.json" if dashboard else root / OUT_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {path} ({len(payload['surfaces'])} surfaces)")
    return path


def main() -> None:
    write_feed_status()


if __name__ == "__main__":
    main()
