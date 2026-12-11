#!/usr/bin/env python3
"""Decide whether a dashboard deploy has anything to publish.

Deploys used to be gated on which upstream workflow finished. Data Pipeline
had a special case, but every Power Zone and LS-algo completion deployed --
including the ~10-second runs whose main job was skipped and which changed
nothing. Between 2026-09-18 and 09-24, 73 of 98 D1 syncs came from such no-op
runs, and a cancelled deploy run still deployed.

The gate is now content-addressed:

* ``fingerprint`` hashes the git object ids of everything a deploy publishes or
  runs (the dashboard tree, the deploy scripts, the seed's inputs) at a commit.
  Identical content gives an identical fingerprint, whichever workflow ran.
* A fully successful deploy (Pages shipped and D1 synced) records its
  fingerprint as the LAST deployed one: a tiny Actions cache entry under the
  prefix ``dashboard-deploy-last-v1-``. The gate restores the newest entry of
  that prefix (actions/cache returns the most recently created match) and
  compares. "Deployed once" is not "deployed now": a revert to content that
  was synced last week differs from the last deploy, so it deploys again.
* ``decide`` turns that into a verdict. Manual dispatches always deploy.
  Pushes and workflow_runs deploy only when the fingerprint differs from the
  last deployed one: every automerge squash is a push, and most change no
  deploy input. The daily schedule -- the recovery path after the 00:00
  UTC quota reset -- also deploys when that day's D1 retention has not run.
  Neither retries on the day a D1 stage was deferred for these inputs: the
  budget is spent until 00:00 UTC.

A lost cache entry costs one redundant deploy, whose D1 stages skip on their
own content checks. One race remains, and heals itself: a revert that lands
while the reverted-from content is still deploying can be judged "already
deployed" by its gate; the next trigger of any kind compares against the
finished deploy and ships it.

* ``superseded`` runs first in the build job, once it holds the
  ``dashboard-deploy`` queue slot. Every build deploys the tip of main, not
  its trigger's commit, and main moves with nearly every upstream run, so the
  fingerprint re-check alone never matched: with ``queue: max`` serving the
  oldest first, each of ~48 queued runs spent ~3 hours shipping a tip that a
  newer queued run would ship again (2026-12-10..11). A build now stands
  down when a newer run of this workflow on main already has its build job
  waiting in that queue: that run deploys the newer tip. Manual dispatches
  never stand down (they can name another ref or force a D1 resync), and the
  daily schedule stands down only for a newer schedule or dispatch, the
  runs that cover the same retention and recovery work. Any API doubt
  deploys, as before.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

FINGERPRINT_VERSION = "dashboard-deploy-inputs-v1"

# What a deploy publishes or executes. The build job checks out the `pages`
# profile (_system, .github, dashboard, Makefile and ten explicit pilot
# inputs). Include those inputs so a research correction republishes the pilots.
DEPLOY_INPUTS = (
    "dashboard",
    "_system/data/evidence_recovery_queue.json",
    "_system/scripts/build_cloudflare_pages_site.py",
    "_system/scripts/prepare_stock_research_publication.py",
    "_system/scripts/financial_changes.py",
    "_system/scripts/stock_summary.py",
    "_system/scripts/publish_stock_summary.py",
    "_system/scripts/stock_summary_sources.json",
    "_system/scripts/financial_change_sources.json",
    "_system/reference/market-data/fundamentals/_sic_map.json",
    "_system/portfolio/registry.json",
    "_system/scripts/stock_one_pagers.py",
    "_system/scripts/stock_research_explorer.py",
    "_system/scripts/stock_research_share_basis.py",
    "_system/scripts/build_stock_research_explorer.py",
    "_system/scripts/stock_valuation_models.py",
    "_system/scripts/stock_valuation_identity.py",
    "_system/scripts/stock_valuation_aliases.py",
    "_system/scripts/valuation_forecast.py",
    "_system/scripts/build_stock_research_history.py",
    "_system/scripts/source_links.py",
    "_system/scripts/document_store.py",
    "_system/scripts/ci_sparse_checkout_paths.py",
    "_system/reference/stock-research",
    "_system/scripts/build_company_research.py",
    "_system/scripts/company_sources.py",
    "_system/scripts/company_research_themes.json",
    "_system/scripts/stage_company_research.py",
    "_system/scripts/stage_investor_history.py",
    "_system/scripts/investor_universe.py",
    "_system/scripts/investor_corpus.py",
    "_system/scripts/build_superinvestor_insights.py",
    "_system/scripts/fund_registry.py",
    "_system/scripts/fund_identity.py",
    "_system/scripts/letter_dedup.py",
    "_system/scripts/letter_date_parser.py",
    "_system/reference/investors/public_roster.json",
    "_system/reference/investors/manager_aliases.json",
    "_system/reference/investors/historical_filers.json",
    "_system/scripts/investor_history.py",
    "_system/scripts/investor_history_checkpoint.py",
    "_system/scripts/global_disclosures.py",
    "_system/scripts/public_holdings.py",
    "_system/scripts/letter_holdings_tables.py",
    "_system/reference/investors/public_holdings_sources.json",
    "_system/reference/investors/required_managers.json",
    "_system/scripts/private_dashboard_assets.py",
    "_system/scripts/stage_pages_functions.py",
    "_system/scripts/validate_portfolio_private_boundary.py",
    "_system/scripts/reconcile_insights_event_summary.py",
    "_system/scripts/export_dashboard_d1_seed.py",
    "_system/scripts/export_sleeve_d1.py",
    "_system/scripts/prune_cloudflare_d1.py",
    "_system/scripts/workflow_run_deploy_gate.py",
    "_system/scripts/ci_checkout_workspace.sh",
    "_system/scripts/ci_dashboard_deploy_mode.sh",
    ".github/workflows/dashboard-pages.yml",
    ".github/actions/deploy-cloudflare-dashboard",
    ".github/actions/preserve-private-dashboard",
    ".github/actions/checkout-vault",
    ".github/actions/publish-dashboard",
) + tuple(
    f"{ticker}/research/{name}"
    for ticker in ("CPRT", "TBBK", "FRMO")
    for name in ("valuation_contract.json", "thesis_card.json", "falsifier_specs.json")
    if ticker != "FRMO" or name != "falsifier_specs.json"
) + tuple(f"{ticker}/research/evidence/sec_companyfacts.json" for ticker in ("CPRT", "TBBK"))

DEPLOY_INPUTS += tuple(f"{ticker}/research/cvr_terms.json" for ticker in ("ABMD.CVR","MRTX.CVR","PRVL.CVR"))

ALWAYS_DEPLOY_EVENTS = {"workflow_dispatch"}

DEPLOY_BRANCH = "main"
BUILD_JOB = "build"
# Which newer runs make a queued build redundant, by this run's event. A
# schedule run owes D1 retention even when the inputs are unchanged, which a
# push or workflow_run would skip, so only runs that also cover it count.
SUPERSEDED_BY = {
    "push": frozenset({"push", "workflow_run", "schedule", "workflow_dispatch"}),
    "workflow_run": frozenset({"push", "workflow_run", "schedule", "workflow_dispatch"}),
    "schedule": frozenset({"schedule", "workflow_dispatch"}),
}
# Run statuses that can still hold a build job that has not started.
ACTIVE_RUN_STATUSES = ("pending", "queued", "waiting", "requested", "in_progress")
# A build job in one of these has passed its `if` and waits for the
# dashboard-deploy slot (pending), a runner (queued) or an approval (waiting).
WAITING_JOB_STATUSES = frozenset({"pending", "queued", "waiting", "requested"})


def object_ids(
    rev: str = "HEAD", paths: tuple[str, ...] = DEPLOY_INPUTS, cwd: Path | None = None
) -> dict[str, str]:
    """Git object id per path at ``rev`` ("absent" when the path does not exist).

    Asks only for %(objectname), which git resolves from tree objects without
    reading the object itself, so it works in a blob-less sparse clone with no
    lazy fetch.
    """
    request = "".join(f"{rev}:{path}\n" for path in paths)
    result = subprocess.run(
        ["git", "cat-file", "--batch-check=%(objectname)"],
        input=request,
        capture_output=True,
        text=True,
        cwd=cwd,
        check=False,
    )
    if result.returncode:
        raise SystemExit(f"git cat-file failed: {result.stderr.strip()}")
    lines = result.stdout.splitlines()
    if len(lines) != len(paths):
        raise SystemExit(f"git cat-file answered {len(lines)} of {len(paths)} paths")
    out: dict[str, str] = {}
    for path, line in zip(paths, lines):
        out[path] = "absent" if line.endswith(" missing") else line.strip()
    return out


def fingerprint(
    rev: str = "HEAD", paths: tuple[str, ...] = DEPLOY_INPUTS, cwd: Path | None = None
) -> str:
    ids = object_ids(rev, paths, cwd)
    payload = (
        FINGERPRINT_VERSION + "\n" + "".join(f"{path} {ids[path]}\n" for path in paths)
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def decide(
    event: str,
    *,
    shipped: bool,
    synced: bool,
    deferred_today: bool,
    pruned_today: bool,
) -> tuple[bool, str]:
    """(should_deploy, reason) for one run of the dashboard deploy workflow.

    ``shipped``: the last deploy that shipped Pages shipped these inputs.
    ``synced``: the last deploy that also completed D1 synced these inputs.
    Tracked apart because a deploy can ship Pages with its D1 work deferred:
    if main then reverts, the site must follow even though D1 last synced
    the reverted-to content.
    """
    if event in ALWAYS_DEPLOY_EVENTS:
        return True, f"{event} always deploys"
    if not shipped:
        return True, "deploy inputs differ from what the site last shipped"
    if not synced:
        if deferred_today:
            return False, (
                "these inputs already shipped today with a D1 stage deferred by the daily "
                "budget; the first deploy after 00:00 UTC retries it"
            )
        return True, "the site has these inputs but D1 is not yet synced for them"
    if event == "schedule" and not pruned_today:
        return True, "inputs unchanged, but today's D1 retention has not run"
    if event in {"workflow_run", "schedule", "push"}:
        return (
            False,
            "deploy inputs unchanged: the last deploy shipped and synced exactly these",
        )
    return True, f"unrecognized event {event!r}; deploying to be safe"


def last_deployed(path: str | None) -> str | None:
    """The fingerprint restored from the newest ``dashboard-deploy-last-v1-``
    cache entry, or None when nothing was restored."""
    if not path:
        return None
    try:
        text = Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text or None


def is_synced(fingerprint: str, last: str | None) -> bool:
    """True only when the LAST fully synced deploy shipped exactly these inputs.

    Having synced these inputs at some earlier point is not enough: after a
    revert, main can match a fingerprint deployed last week while the site
    and D1 hold newer content.
    """
    return bool(fingerprint) and last == fingerprint


def queued_build(jobs: Iterable[dict]) -> dict | None:
    """The run's build job when it is waiting to start, else None.

    Only once every other job has finished has the build's `if` been
    evaluated; before that a listed build may still be skipped by its gate.
    """
    jobs = list(jobs)
    build = next((job for job in jobs if job.get("name") == BUILD_JOB), None)
    if build is None or build.get("status") not in WAITING_JOB_STATUSES:
        return None
    if any(
        job.get("status") != "completed" for job in jobs if job is not build
    ):
        return None
    return build


def find_superseding_run(
    *,
    event: str,
    ref: str,
    run_id: int,
    run_number: int,
    runs: Callable[[], Iterable[dict]],
    jobs_of: Callable[[int], Iterable[dict]],
) -> tuple[dict | None, str]:
    """(newer run whose queued build makes this one redundant, reason).

    ``runs()`` lists this workflow's runs that have not completed; it is not
    called for exempt runs. The newest eligible run wins; jobs are fetched
    only for candidates.
    """
    eligible = SUPERSEDED_BY.get(event)
    if eligible is None:
        return None, f"{event} builds never stand down for a newer run"
    if ref != f"refs/heads/{DEPLOY_BRANCH}":
        return None, f"this run deploys {ref!r}, not {DEPLOY_BRANCH}"
    candidates = sorted(
        (
            run
            for run in runs()
            if run.get("id") != run_id
            and int(run.get("run_number") or 0) > run_number
            and run.get("head_branch") == DEPLOY_BRANCH
            and run.get("event") in eligible
        ),
        key=lambda run: int(run.get("run_number") or 0),
        reverse=True,
    )
    for run in candidates:
        if queued_build(jobs_of(int(run["id"]))) is not None:
            return run, (
                f"newer {run.get('event')} run #{run.get('run_number')} "
                f"({run.get('id')}) is queued to deploy the tip of {DEPLOY_BRANCH}"
            )
    return None, f"no newer run of this workflow has a build queued on {DEPLOY_BRANCH}"


class GitHubApi:
    def __init__(self, repo: str, token: str, api_url: str = "https://api.github.com"):
        self.repo = repo
        self.token = token
        self.api_url = api_url.rstrip("/")

    def get(self, path: str, **params: object) -> dict:
        query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        url = f"{self.api_url}/repos/{self.repo}/{path}" + (f"?{query}" if query else "")
        request = urllib.request.Request(
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.token}",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "dashboard-deploy-gate",
            },
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)

    def active_runs(self, workflow: str, max_pages: int = 5) -> list[dict]:
        runs: dict[int, dict] = {}
        for status in ACTIVE_RUN_STATUSES:
            for page in range(1, max_pages + 1):
                batch = self.get(
                    f"actions/workflows/{urllib.parse.quote(workflow)}/runs",
                    branch=DEPLOY_BRANCH,
                    status=status,
                    per_page=100,
                    page=page,
                ).get("workflow_runs") or []
                for run in batch:
                    runs[int(run["id"])] = run
                if len(batch) < 100:
                    break
        return list(runs.values())

    def jobs_of(self, run_id: int) -> list[dict]:
        return self.get(
            f"actions/runs/{run_id}/jobs", filter="latest", per_page=100
        ).get("jobs") or []


def check_superseded(
    *,
    event: str,
    ref: str,
    run_id: int,
    run_number: int,
    workflow: str,
    api: GitHubApi | None,
) -> dict[str, str]:
    """Workflow outputs for the ``superseded`` command; fails open."""

    def runs() -> list[dict]:
        if api is None:
            raise RuntimeError("no GitHub token or repository")
        return api.active_runs(workflow)

    def jobs_of(run: int) -> list[dict]:
        assert api is not None
        return api.jobs_of(run)

    try:
        newer, reason = find_superseding_run(
            event=event,
            ref=ref,
            run_id=run_id,
            run_number=run_number,
            runs=runs,
            jobs_of=jobs_of,
        )
    except Exception as exc:  # noqa: BLE001 - any doubt deploys
        newer, reason = None, f"could not list newer runs ({exc}); deploying to be safe"
    return {
        "superseded": "true" if newer else "false",
        "superseded_by": str(newer["id"]) if newer else "",
        "reason": reason,
    }


def _flag(value: str | None) -> bool:
    return str(value or "").strip().lower() == "true"


def _write_outputs(path: str | None, values: dict[str, str]) -> None:
    lines = "".join(f"{key}={value}\n" for key, value in values.items())
    sys.stdout.write(lines)
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="command", required=True)

    fp = sub.add_parser("fingerprint", help="hash the deploy inputs at a commit")
    fp.add_argument("--rev", default="HEAD")
    fp.add_argument("--github-output", default=os.environ.get("GITHUB_OUTPUT"))

    sp = sub.add_parser(
        "superseded", help="stand down when a newer run's build is already queued"
    )
    sp.add_argument("--event", default=os.environ.get("GITHUB_EVENT_NAME", ""))
    sp.add_argument("--ref", default=os.environ.get("GITHUB_REF", ""))
    sp.add_argument("--run-id", type=int, default=int(os.environ.get("GITHUB_RUN_ID") or 0))
    sp.add_argument(
        "--run-number", type=int, default=int(os.environ.get("GITHUB_RUN_NUMBER") or 0)
    )
    sp.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    sp.add_argument("--workflow", default="dashboard-pages.yml")
    sp.add_argument("--api-url", default=os.environ.get("GITHUB_API_URL", "https://api.github.com"))
    sp.add_argument("--github-output", default=os.environ.get("GITHUB_OUTPUT"))

    dc = sub.add_parser("decide", help="turn cache lookups into should_deploy")
    dc.add_argument("--event", required=True)
    dc.add_argument(
        "--fingerprint", default="", help="this run's deploy-input fingerprint"
    )
    dc.add_argument(
        "--last-file",
        default="",
        help="file holding the last fully synced deploy's fingerprint (restored from "
        "the newest dashboard-deploy-last-v1- cache entry); missing means unknown",
    )
    dc.add_argument(
        "--shipped-file",
        default="",
        help="file holding the last deploy's fingerprint that shipped Pages, D1 synced or "
        "not (restored from the newest dashboard-deploy-shipped-v1- cache entry)",
    )
    dc.add_argument("--deferred-hit", default="false")
    dc.add_argument("--pruned-hit", default="false")
    dc.add_argument("--github-output", default=os.environ.get("GITHUB_OUTPUT"))

    args = parser.parse_args(argv)
    if args.command == "fingerprint":
        _write_outputs(
            args.github_output,
            {
                "hash": fingerprint(args.rev),
                "utc_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            },
        )
        return 0
    if args.command == "superseded":
        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
        api = GitHubApi(args.repo, token, args.api_url) if token and args.repo else None
        _write_outputs(
            args.github_output,
            check_superseded(
                event=args.event,
                ref=args.ref,
                run_id=args.run_id,
                run_number=args.run_number,
                workflow=args.workflow,
                api=api,
            ),
        )
        return 0
    last = last_deployed(args.last_file)
    shipped = last_deployed(args.shipped_file)
    deploy, reason = decide(
        args.event,
        shipped=is_synced(args.fingerprint, shipped),
        synced=is_synced(args.fingerprint, last),
        deferred_today=_flag(args.deferred_hit),
        pruned_today=_flag(args.pruned_hit),
    )
    _write_outputs(
        args.github_output,
        {
            "should_deploy": "true" if deploy else "false",
            "reason": reason,
            "last_deployed": last or "none",
            "last_shipped": shipped or "none",
        },
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
