"""Point-in-time SPAC backtest and coverage reports."""

from __future__ import annotations

import argparse
import random
import statistics
from collections import Counter, defaultdict
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path

from .census import collect_census
from .common import (
    ET,
    ROOT,
    UTC,
    atomic_bytes,
    load_config,
    lock_file,
    read_json,
    write_json,
)
from .historical import HistoricalTape, coverage, daily_rows
from .paper import PaperBook
from .sources import PublicCache, PublicDataError

BASELINES = ("all_rights", "sponsor_blind", "random_entry")


def bootstrap_ci(positions, samples):
    if not positions or samples <= 0:
        return None
    by_issuer = defaultdict(list)
    for position in positions:
        by_issuer[position["spac_id"]].append(position["pnl"]["net"])
    clusters = list(by_issuer.values())
    randomizer = random.Random(20261210)
    summary = []
    for _ in range(samples):
        draw = randomizer.choices(clusters, k=len(clusters))
        summary.append(sum(sum(values) for values in draw) / sum(map(len, draw)))
    summary.sort()
    return [summary[int(0.05 * (samples - 1))], summary[int(0.95 * (samples - 1))]]


def metrics(records, samples):
    observations = list(records)
    entries = [record for record in observations if record["entry"]]
    closed = [record for record in entries if record["pnl"]]
    net = [record["pnl"]["net"] for record in closed]
    gains, losses = (
        [value for value in net if value > 0],
        [value for value in net if value < 0],
    )
    by_vintage = defaultdict(list)
    quarterly_loss = defaultdict(float)
    for row in closed:
        mark = row["exit"]["date"]
        value = row["pnl"]["net"]
        by_vintage[row["entry"]["date"][:4]].append(value)
        if value < 0:
            quarterly_loss[f"{mark[:4]}-Q{(int(mark[5:7]) - 1) // 3 + 1}"] += -value
    bets = [
        record
        for record in closed
        if record["inputs"]["p_star"] is not None
        and record["exit"]["reason"] in {"closed", "liquidated", "terminated"}
    ]
    realized = (
        sum(row["exit"]["reason"] == "closed" for row in bets) / len(bets)
        if bets
        else None
    )
    breakeven = (
        statistics.mean(row["inputs"]["p_star"] for row in bets) if bets else None
    )
    adv = [
        entry["inputs"]["common_avg_vol_20d"]
        if entry["strategy"] == "S5"
        else entry["inputs"]["right_avg_vol_20d"]
        for entry in entries
    ]
    adv = [value for value in adv if value is not None]
    unknown_borrow = sum(
        "borrow_unknown" in position["pass_reasons"] for position in observations
    )
    return {
        "signals": len(observations),
        "paper_entries": len(entries),
        "closed": len(closed),
        "unresolved_or_unpriced_exits": len(entries) - len(closed),
        "tradable_share": len(entries) / len(observations) if observations else None,
        "no_borrow_rate": unknown_borrow / len(observations) if observations else None,
        "net_win_rate": len(gains) / len(net) if net else None,
        "observed_close_rate": realized,
        "mean_break_even": breakeven,
        "close_rate_minus_break_even": realized - breakeven if bets else None,
        "mean_net_pnl": statistics.mean(net) if net else None,
        "median_net_pnl": statistics.median(net) if net else None,
        "worst_net_pnl": min(net) if net else None,
        "payoff_ratio": -statistics.mean(gains) / statistics.mean(losses)
        if gains and losses
        else None,
        "net_by_entry_year": {
            year: sum(values) for year, values in sorted(by_vintage.items())
        },
        "worst_quarter_loss_share": max(quarterly_loss.values())
        / sum(quarterly_loss.values())
        if losses
        else None,
        "average_days_held": statistics.mean(row["pnl"]["days_held"] for row in closed)
        if closed
        else None,
        "median_adv": statistics.median(adv) if adv else None,
        "mean_net_ci90": bootstrap_ci(closed, samples),
        "pass_reasons": dict(
            Counter(
                reason for record in observations for reason in record["pass_reasons"]
            )
        ),
        "failures_marked_at_zero": sum(
            row["strategy"] == "S2"
            and row["exit"]["reason"] in {"terminated", "liquidated"}
            for row in closed
        ),
    }


def run_backtest(census, tape, config):
    # OBSERVED does not assume a shortable share. Scenario books may assume
    # historical borrow when the input is missing and apply the configured fee cap.
    cohorts = config["backtest_start"]
    scenarios = [("observed_borrow", None, 0)]
    scenarios.extend(
        (f"borrow_{fee:g}pct_delivery_{loss:g}", fee, loss)
        for fee in config["costs"]["borrow_grid_pct"]
        for loss in config["costs"]["delivery_recall_scenarios"]
    )
    books = {
        (year, label): PaperBook(collapse_passes=True)
        for year in cohorts
        for label, _, _ in scenarios
    }
    despac_books = {label: PaperBook(collapse_passes=True) for label, _, _ in scenarios}
    has_tape = bool(tape.series)
    session_count = 0
    last = None
    if has_tape:
        for day, stamp, rows, random_dates in daily_rows(census, tape, config):
            session_count += 1
            last = day
            for label, fee, loss in scenarios:
                assumptions = {
                    **config,
                    "costs": {
                        **config["costs"],
                        "delivery_recall_loss_per_share": loss,
                    },
                }
                despac = [row for row in rows if row["status"] == "closed"]
                despac_books[label].day(
                    despac, day, stamp, assumptions, assumed_fee=fee, selectors=("S5",)
                )
                for year in cohorts:
                    by_year = [row for row in rows if row["vintage"] >= year]
                    books[year, label].day(
                        by_year,
                        day,
                        stamp,
                        assumptions,
                        assumed_fee=fee,
                        random_dates=random_dates,
                        selectors=("S1", "S2"),
                        baselines=BASELINES if fee is None else (),
                    )

    def grouped(book, strategies, baselines=()):
        groups = defaultdict(list)
        for row in book.latest.values():
            name = row["baseline"] or row["strategy"]
            if name == "S5":
                name += f"_{row['inputs']['horizon_sessions']}d"
            groups[name].append(row)
        return {
            key: metrics(groups[key], config["bootstrap_samples"]) if has_tape else None
            for key in (*strategies, *baselines)
        }

    rights_results = {
        str(year): {
            "coverage": coverage(census, tape, year),
            "scenarios": {
                label: grouped(
                    books[year, label], ("S1", "S2"), BASELINES if fee is None else ()
                )
                for label, fee, _ in scenarios
            },
        }
        for year in cohorts
    }
    horizons = tuple(f"S5_{day}d" for day in config["s5_horizons"])
    report = {
        "schema_version": "spac_backtest.v1",
        "classification": "INFERENCE",
        "filing_cutoff": census["cutoff"],
        "status": "simulated" if has_tape else "coverage_only",
        "sessions_simulated": session_count,
        "last_session": last,
        "history": {
            key: census[key]
            for key in (
                "start",
                "quarters",
                "index_ipo_ciks",
                "examined_ciks",
                "counts",
                "pilot",
                "errors",
            )
        },
        "price_sources": sorted(tape.sources),
        "confirmed_spacs": len(census["issuers"]),
        "issuer_outcomes": dict(Counter(item["outcome"] for item in census["issuers"])),
        "rights": rights_results,
        "despac": {
            "start": config["despac_start"],
            "scenarios": {
                label: grouped(book, horizons) for label, book in despac_books.items()
            },
        },
        "config": config,
        "caveats": [
            "FACT — SEC IPO index discovery retains delisted names and documented failures.",
            "UNKNOWN — Delisted prices and historical locate availability are incomplete.",
            "INFERENCE — A zero exit mark models a rights failure when entry premium is known. Missing entry premiums have no P&L.",
            "INFERENCE — Borrow-grid scenarios assume availability only where no real indication was captured, and still apply fee caps.",
            "INFERENCE — Rights spread, equity commission, volume-tier slippage and modeled delivery losses come from the saved config.",
            "INFERENCE — Intervals bootstrap issuers, and report the 5th and 95th percentiles for mean net P&L.",
            "Repeated unchanged pass decisions for the same setup are counted once.",
        ],
    }
    return report


def write_report(output, report, date_label):
    folder = output / "backtest"
    write_json(folder / f"results_{date_label}.json", report)
    body = [
        f"# SPAC backtest · {date_label}",
        "",
        f"FACT — {report['confirmed_spacs']} filing-confirmed SPACs from {report['history']['examined_ciks']} examined IPO candidates.",
        f"FACT — Filing cutoff {report['filing_cutoff']}. SEC index quarters read {len(report['history']['quarters'])}.",
        f"FACT — Issuer outcomes {', '.join(f'{key} {value}' for key, value in sorted(report['issuer_outcomes'].items()))}.",
        "",
    ]
    if report["history"]["pilot"]:
        body.extend(
            [
                "UNKNOWN — The pilot sampled candidates by vintage. Census completeness is unverified.",
                "",
            ]
        )
    if count := report["history"]["counts"].get("rights_case_studies"):
        body.extend(
            [
                f"FACT — The pilot also includes {count} SEC-indexed rights case studies.",
                "",
            ]
        )
    if report["history"]["errors"]:
        body.extend(
            [
                f"UNKNOWN — {len(report['history']['errors'])} SEC index or issuer fetch failures. Details are in the JSON.",
                "",
            ]
        )
    if report["status"] == "coverage_only":
        body.extend(
            [
                "UNKNOWN — No eligible daily price vintages were available. P&L, win rates and confidence intervals are null.",
                "",
            ]
        )
    for year, study in report["rights"].items():
        body.extend(
            [
                f"## Rights IPOs since {year}",
                "",
                "| Vintage | Rights SPACs | With right prices | Paired prices | Failure | Delisted | Unpriced failures | Price coverage |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for vintage, row in sorted(study["coverage"].items()):
            body.append(
                f"| {vintage} | {row['rights_spacs']} | {row['with_right_prices']} | {row['with_matched_prices']} | "
                f"{row['terminated_or_liquidated']} | {row['delisted']} | {row['failures_without_right_price']} | {row['price_coverage_pct']:.1f}% |"
            )
        body.append("")
        append_metrics(body, study["scenarios"])
    body.extend([f"## De-SPAC common since {report['despac']['start']}", ""])
    append_metrics(body, report["despac"]["scenarios"])
    body.extend(
        [
            "## Assumptions and coverage limits",
            "",
            *(f"- {item}" for item in report["caveats"]),
            "",
        ]
    )
    atomic_bytes(folder / f"report_{date_label}.md", "\n".join(body).encode())


def append_metrics(body, scenarios):
    if not any(
        metric is not None
        for groups in scenarios.values()
        for metric in groups.values()
    ):
        return

    def show(value):
        if value is None:
            return "UNKNOWN"
        if isinstance(value, list):
            return " to ".join(f"{item:.3f}" for item in value)
        return str(value) if isinstance(value, int) else f"{value:.3f}"

    body.extend(
        [
            "INFERENCE — Paper outcomes in dollars per modeled position. S5 horizons represent independent positions.",
            "",
            "| Scenario | Rule | Signals | Entries | Closed | Mean net | 90% interval | Worst net |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for label, groups in scenarios.items():
        for name, metric in groups.items():
            cols = [
                show(metric[key])
                for key in (
                    "signals",
                    "paper_entries",
                    "closed",
                    "mean_net_pnl",
                    "mean_net_ci90",
                    "worst_net_pnl",
                )
            ]
            body.append(f"| {label} | {name} | {' | '.join(cols)} |")
    body.append("")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT)
    parser.add_argument("--config", type=Path, default=ROOT / "config.yaml")
    parser.add_argument("--cache", type=Path, default=ROOT / "cache")
    parser.add_argument(
        "--prices", type=Path, help="Point-in-time, unadjusted USD close CSV"
    )
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument(
        "--census-limit",
        type=int,
        help="Pilot: cap the number of candidate issuers to inspect",
    )
    parser.add_argument("--reuse-census", action="store_true")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args(argv)
    config = load_config(args.config)
    now = datetime.now(UTC)
    date_label = now.astimezone(ET).date().isoformat()
    path = args.output / "backtest/census.json"
    try:
        if not 1 <= args.workers <= 12 or (
            args.census_limit is not None and args.census_limit < 1
        ):
            raise ValueError("Use 1–12 workers and a positive census limit")
        with lock_file(args.output / ".refresh.lock"):
            if args.reuse_census:
                data = read_json(path)
                if not data or data["schema_version"] != "spac_census.v1":
                    raise ValueError(f"No verified census at {path}")
            else:
                start = min(*config["backtest_start"], config["despac_start"])
                source_lock = (
                    nullcontext()
                    if args.offline
                    else lock_file(args.cache / ".source.lock")
                )
                with source_lock:
                    data = collect_census(
                        PublicCache(args.cache, offline=args.offline),
                        path,
                        start,
                        now,
                        args.workers,
                        args.census_limit,
                    )
            if data["start"] > min(*config["backtest_start"], config["despac_start"]):
                raise ValueError("The census starts after the configured study window")
            tape = HistoricalTape(args.output, args.prices)
            report = run_backtest(data, tape, config)
            write_report(args.output, report, date_label)
            print(
                f"{report['confirmed_spacs']} confirmed SPACs. Backtest status {report['status']}."
            )
    except (ValueError, OSError, PublicDataError) as exc:
        parser.exit(1, f"SPAC backtest: {exc}\n")


if __name__ == "__main__":
    main()
