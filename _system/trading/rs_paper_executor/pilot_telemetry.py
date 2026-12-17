"""NY4 sends a masked report to a write-only receiver on Box R."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

ACCOUNT = "e1cac493b315c8fd7398500dd1bfd687"
PENDING = Path("/var/lib/rs-pilot-telemetry/inbox/pending.json")
KEY = "pilot/ny4/status-latest.json"
COMMAND = "publish-rs-pilot-report"
READ_COMMAND = "read-rs-pilot-summary"
MAX_BYTES = 96_000
MAX_PILOT_TARGET_NOTIONAL = 10_000
MAX_AGE = 180
MAX_SOURCE_OBSERVATION_GAP = timedelta(minutes=2)
LIVE_SOURCE_DELAYS = (timedelta(minutes=5), timedelta(minutes=10))
ARCHIVE_AND_ANALYSIS_DELAYS = (timedelta(minutes=2), timedelta(minutes=3))
COVERAGE_PREFIX = "coverage:"
LEGACY_COVERAGE_REASON = "Source reachable; earlier announcement coverage is incomplete"
ARMED_ALERT = "RS pilot armed for the approved session. Check SSI for gates and ticket status."


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def checked(body, *, current=True):
    if not 0 < len(body) <= MAX_BYTES:
        raise ValueError("Invalid pilot report length")
    report = json.loads(body)
    if (
        report.get("schema") != "rs_pilot_status.v1"
        or not re.fullmatch(r"U\*\*\*\d{4}", report.get("account", ""))
        or report.get("client_id") != 60 or report.get("max_names") != 1
        or type(report.get("armed")) is not bool
        or not 0 < report.get("target_notional", 0) <= MAX_PILOT_TARGET_NOTIONAL
    ):
        raise ValueError("Invalid masked pilot report identity")
    clock = datetime.fromisoformat(report["observed_at"])
    if clock.tzinfo is None:
        raise ValueError("Missing pilot time zone")
    if current and not -5 <= (datetime.now(timezone.utc) - clock).total_seconds() <= MAX_AGE:
        raise ValueError("Pilot report is outside the acceptance window")
    return report, clock


def read_local_report(path):
    # The upload service reads a fixed file from the receiver's inbox. Reject
    # unexpected inode types before reading and never follow symlinks.
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as data:
        meta = os.fstat(data.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_size > MAX_BYTES:
            raise ValueError("Invalid pilot inbox file")
        return data.read(MAX_BYTES + 1)


def bot_summary(report, *, now=None):
    """The agent channel carries operational status and no ticket identifiers."""
    now = now or datetime.now(timezone.utc)
    observed = datetime.fromisoformat(report["observed_at"])
    fresh = -5 <= (now - observed).total_seconds() <= 120
    feed, evidence, ticket = report.get("feed") or {}, report.get("evidence") or {}, report.get("ticket") or {}
    def count(value):
        return value if type(value) is int and value >= 0 else None
    watcher = report.get("watchdog_state")
    if watcher not in ("idle", "holding", "watching_ticket", "recovery_required", "needs_review", "no_current_report"):
        watcher = "no_current_report"
    return {
        "schema": "rs_pilot_bot_status.v1",
        "observed_at": report["observed_at"],
        "session_day": report["session_day"],
        "current": fresh,
        "armed_at_observation": report["armed"],
        "launch_mode": (report.get("launch_mode")
                        if report.get("launch_mode") in ("automatic", "supervised") else None),
        "feed_fresh_at_observation": feed.get("fresh") is True,
        "recent_announcements": count(feed.get("recent_count")),
        "halt_clear_count": count(evidence.get("halt_clear_current")),
        "ssr_clear_count": count(evidence.get("ssr_clear_current")),
        "watchdog_state": watcher,
        "broker_recovery_enabled": report.get("broker_recovery_enabled") is True,
        "order_count": len(ticket.get("orders") or []),
        "broker_confirmed_flat": ticket.get("broker_confirmed_flat") is True,
    }


def receive(body, destination=PENDING):
    import fcntl

    _, proposed = checked(body)
    with destination.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            if checked(read_local_report(destination), current=False)[1] >= proposed:
                return False
        except FileNotFoundError:
            pass
        with NamedTemporaryFile("wb", dir=destination.parent, delete=False) as target:
            staging = Path(target.name)
            os.fchmod(target.fileno(), 0o640)
            target.write(body)
            target.flush()
            os.fsync(target.fileno())
        try:
            os.replace(staging, destination)
        finally:
            staging.unlink(missing_ok=True)
    return True


def alert_state(report):
    ticket = report.get("ticket") or {}
    if report.get("watchdog_state") == "needs_review" and report.get("watchdog_issue") == "flat_confirmation_missing":
        return "RS journal flat, broker confirmation missing. Operator: reconcile the ticket to independent broker records."
    if report.get("watchdog_state") in {"recovery_required", "needs_review"}:
        return "RS pilot needs attention. The NY4 watchdog flagged the local journal."
    if ticket.get("broker_confirmed_flat") is True:
        return "RS pilot completed. IBKR confirmed the ticket flat."
    if ticket.get("orders"):
        return "RS pilot has live order activity. Check the SSI Execution tab for the ticket."
    # The relay may receive reports from an older NY4 exporter during rollout.
    due = {row["ticker"] for row in report.get("candidates", [])
           if row.get("review_due_at") and row.get("ticker")
           and row.get("result") == "passes_screen"
           and type(row.get("score")) in (int, float) and 0 <= row["score"] <= 100
           and (row["score"] >= 60 if report.get("sizing_mode") != "score_bands"
                else type(row.get("target_ceiling")) in (int, float)
                and 0 < row["target_ceiling"] <= MAX_PILOT_TARGET_NOTIONAL)
           and (row.get("effective_date") or "") > report["session_day"]}
    if due:
        names = ", ".join(sorted(due)[:8])
        return f"RS review due within five minutes for {names}. Check SSI Execution for the remaining checks."
    if not report.get("post_close_review") and (report.get("feed") or {}).get("fresh") is False:
        return "RS announcement feed is overdue. Check SSI Execution for the saved and received times."
    if (report.get("post_close_review") and any(row.get("unmatched_count", 0) for row in report.get("reconciliation", []))):
        return "RS daily reconciliation found unmatched source notices. Review SSI Execution."
    if report.get("armed") is True:
        return ARMED_ALERT


def read_alert_state(path, day):
    state = {"day": day, "last_alert": None, "sources": {}}
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return state
    try:
        saved = json.loads(raw)
    except ValueError:
        if raw.startswith(day + " "):
            state["last_alert"] = raw[len(day) + 1:]
        return state
    if not isinstance(saved, dict):
        return state
    if saved.get("day") == day:
        return saved
    # Archive coverage remains unresolved across the session boundary. Daily
    # arm notices and current source health still start a new session.
    state["sources"] = {
        name: {"first_seen": issue["first_seen"], "notified": True}
        for name, issue in (saved.get("sources") or {}).items()
        if name.startswith(COVERAGE_PREFIX) and issue.get("notified")
    }
    state["observed_at"] = saved.get("observed_at")
    state["arm_announced"] = False
    return state


def source_alert_delays(name):
    if name.startswith(COVERAGE_PREFIX) or name == "announcement analysis":
        return ARCHIVE_AND_ANALYSIS_DELAYS
    return LIVE_SOURCE_DELAYS


def sustained_source_issues(report, state, observed):
    issues = report.get("sources_behind")
    if (not isinstance(issues, list) or report.get("post_close_review")
            or (report.get("feed") or {}).get("fresh") is not True):
        # An unavailable feed cannot prove that an individual source recovered.
        state.pop("last_source_observation", None)
        return []
    last = state.get("last_source_observation")
    continuous = last and observed - datetime.fromisoformat(last) <= MAX_SOURCE_OBSERVATION_GAP
    clock = observed.isoformat()
    state["last_source_observation"] = clock
    behind, unknown_coverage = set(), set()
    for row in issues:
        name = row["source"]
        coverage_only = (row.get("kind") == "archive_coverage"
                         or row.get("reason") == LEGACY_COVERAGE_REASON)
        if coverage_only or row.get("coverage_gap") is True:
            behind.add(COVERAGE_PREFIX + name)
        if not coverage_only:
            behind.add(name)
            if "coverage_gap" not in row:
                # Older reporters often exposed only the current failure.
                unknown_coverage.add(COVERAGE_PREFIX + name)
    sources = state["sources"]
    for name, incident in list(sources.items()):
        if name in behind:
            if not continuous or ("clear_since" in incident and not incident["notified"]):
                incident["first_seen"] = clock
            incident.pop("clear_since", None)
        elif name in unknown_coverage:
            incident.pop("clear_since", None)
        elif not incident["notified"]:
            del sources[name]
        else:
            if not continuous:
                incident.pop("clear_since", None)
            clear_since = incident.setdefault("clear_since", clock)
            _, recovery_delay = source_alert_delays(name)
            if observed - datetime.fromisoformat(clear_since) >= recovery_delay:
                del sources[name]
    ready = []
    for name in behind:
        incident = sources.setdefault(name, {"first_seen": clock, "notified": False})
        alert_delay, _ = source_alert_delays(name)
        if not incident["notified"] and observed - datetime.fromisoformat(incident["first_seen"]) >= alert_delay:
            ready.append(name)
    return sorted(ready)


def write_alert_state(path, state):
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as target:
        staging = Path(target.name)
        json.dump(state, target, separators=(",", ":"))
    try:
        os.replace(staging, path)
    finally:
        staging.unlink(missing_ok=True)


def notify_slack(report, webhook, state_path, *, opener=None):
    if not webhook:
        return
    if not re.fullmatch(r"https://hooks\.slack\.com/services/[A-Z0-9]+/[A-Z0-9]+/[A-Za-z0-9]+", webhook):
        raise ValueError("Invalid RS-specific Slack webhook")
    state = read_alert_state(state_path, report["session_day"])
    observed = datetime.fromisoformat(report["observed_at"])
    last_observed = state.get("observed_at")
    if last_observed and observed <= datetime.fromisoformat(last_observed):
        return
    state["observed_at"] = observed.isoformat()
    incidents = sustained_source_issues(report, state, observed)
    live = [name for name in incidents if not name.startswith(COVERAGE_PREFIX)]
    chosen = (live or incidents)[:8]
    primary = alert_state(report)
    armed = report.get("armed") is True
    if "arm_announced" not in state:
        # An older relay's last message may have replaced its armed notice.
        state["arm_announced"] = armed and (bool(last_observed) or state["last_alert"] == ARMED_ALERT)
    if not armed:
        state["arm_announced"] = False

    if primary in (None, ARMED_ALERT):
        state["last_alert"] = None
    health_alert = primary not in (None, ARMED_ALERT) and primary != state["last_alert"]
    arm_alert = primary == ARMED_ALERT and not state["arm_announced"]
    source_alert = not (health_alert or arm_alert) and bool(chosen)
    message = primary if health_alert or arm_alert else None
    if source_alert:
        names = ", ".join(name.removeprefix(COVERAGE_PREFIX) for name in chosen)
        message = (f"RS sources need attention. Check SSI Execution for {names}." if live
                   else f"RS announcement archive coverage is incomplete for {names}. Check SSI Execution.")
    if message:
        request = Request(webhook, data=json.dumps({"text": message}).encode(),
                          headers={"Content-Type": "application/json"}, method="POST")
        opener = opener or build_opener(NoRedirect)
        try:
            with opener.open(request, timeout=8) as response:
                if response.read(32).strip() != b"ok":
                    raise OSError("Slack did not acknowledge delivery")
        except OSError:
            # A failed delivery remains pending for the next report.
            print("RS Slack delivery failed", file=sys.stderr)
        else:
            if source_alert:
                for name in chosen:
                    state["sources"][name]["notified"] = True
            elif arm_alert:
                state["arm_announced"] = True
            else:
                state["last_alert"] = message
            print("RS Slack transition acknowledged")
    write_alert_state(state_path, state)


def publish(body, *, token, account, opener=None):
    report, proposed = checked(body)
    if not token or account != ACCOUNT:
        raise ValueError("Pilot report publisher lacks the expected R2 credentials")
    endpoint = (f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/r2/buckets/"
                "single-stock-reverse-splits-evidence/objects/")
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    opener = opener or build_opener(NoRedirect)
    def put(key, *, once=False):
        try:
            with opener.open(Request(endpoint + key, headers=headers), timeout=12) as current:
                if checked(current.read(MAX_BYTES + 1), current=False)[1] >= proposed or once:
                    return False
        except HTTPError as error:
            if error.code != 404:
                raise
        with opener.open(Request(endpoint + key, data=body, headers=headers, method="PUT"), timeout=12) as result:
            if not 200 <= result.status < 300:
                raise OSError("Pilot report was not acknowledged")
        return True

    if report.get("post_close_review") and re.fullmatch(r"\d{4}-\d{2}-\d{2}", report.get("session_day", "")):
        put(f"pilot/ny4/daily/{report['session_day']}.json", once=True)
    if not put(KEY):
        return False
    print(json.dumps({"pilot_report_uploaded": report["observed_at"], "bytes": len(body)}))
    return True


def send(*, force=False):
    # The receiver and uploader use the stand-alone script and import no RS
    # broker or market data dependencies.
    from .pilot_status import snapshot
    from .pilot_timing import ET
    from .policy import Calendar
    from .safety import timestamp

    at = datetime.now(timezone.utc)
    now = at.isoformat()
    if not force:
        session = Calendar().for_day(at.astimezone(ET).date().isoformat())
        if not session or not timestamp(session["open"]) - timedelta(minutes=25) <= at < timestamp(session["close"]) + timedelta(minutes=12):
            return
    report = snapshot(
        "/etc/rs-live/config.json", "/var/lib/rs-feed-check/feed/operations.json",
        "/var/lib/rs-feed-check/evidence.json", "/var/lib/rs-live/state.sqlite", now,
        use_watchdog_ticket=True,
    )
    body = json.dumps(report, separators=(",", ":"), allow_nan=False).encode()
    checked(body)
    proc = subprocess.run(
        [
            "/usr/bin/ssh", "-F", "/dev/null", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
            "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=8",
            "-o", "UserKnownHostsFile=/etc/rs-live/box-r-report.known_hosts",
            "-i", "/var/lib/rs-live/telemetry/box-r", "-T",
            "rs-pilot-ingest@100.51.253.151", COMMAND,
        ],
        input=body, stdout=subprocess.PIPE, check=True, timeout=16,
    )
    if proc.stdout.strip() != b"RS report accepted":
        raise OSError("Box R did not acknowledge the masked report")
    print(json.dumps({"pilot_report_sent": now, "bytes": len(body)}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("send", "receive", "publish", "summary"))
    parser.add_argument("--once-off-hours", action="store_true")
    args = parser.parse_args()
    if args.command == "receive":
        if os.environ.get("SSH_ORIGINAL_COMMAND") != COMMAND:
            raise SystemExit("Use the RS report command")
        receive(sys.stdin.buffer.read(MAX_BYTES + 1))
        print("RS report accepted")
    elif args.command == "summary":
        if os.environ.get("SSH_ORIGINAL_COMMAND") != READ_COMMAND:
            raise SystemExit("Use the read-only RS summary command")
        report, _ = checked(read_local_report(PENDING), current=False)
        print(json.dumps(bot_summary(report), separators=(",", ":"), allow_nan=False))
    elif args.command == "publish":
        if PENDING.exists():
            body = read_local_report(PENDING)
            publish(body, token=os.environ.get("CLOUDFLARE_API_TOKEN"),
                    account=os.environ.get("CLOUDFLARE_ACCOUNT_ID"))
            notify_slack(checked(body)[0], os.environ.get("RS_PILOT_SLACK_WEBHOOK"),
                         Path("/var/lib/rs-pilot-telemetry/outbox/slack-last"))
    else:
        send(force=args.once_off_hours)


if __name__ == "__main__":
    main()
