"""Versioned experiment policy; original shadow policies are never changed."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import asdict, dataclass
from datetime import time
import hashlib
import json
from pathlib import Path

from .safety import SafetyError, integer, number, timestamp

CANCEL_CONFIRM_SECONDS = 30
SCORED_REPEATS = "rs_live_scored_repeats.v2"
SPLIT_FIVE = "rs_live_split_open_five.v1"
NBB_PLUS_CENT = "nbb_plus_cent"
NBB_PLUS_TICK = "nbb_plus_tick"
FIVE_RULES = "ny4_rs_client60_split_open_five.v1"
SCREEN_VERSION = "reverse_split_live.v2"
SCORE_BANDS = ((0, 1), (50, 1.25), (60, 1.5), (70, 2))


def score_multiplier(score):
    if type(score) not in (int, float) or not 0 <= score <= 100:
        raise SafetyError("invalid financial score")
    return next(weight for floor, weight in reversed(SCORE_BANDS) if score >= floor)


def entry_cutoff_time(value):
    if value is None:
        return None
    try:
        cutoff = time.fromisoformat(value)
        if cutoff.strftime("%H:%M") == value:
            return cutoff
    except (TypeError, ValueError):
        pass
    raise SafetyError("entry cutoff must be an Eastern time in HH:MM format")


@dataclass(frozen=True)
class Policy:
    version: str = "rs_paper_all_scoreable.v1"
    target_notional: float = 5000
    max_name_notional: float = 50000
    max_gross_notional: float = 150000
    max_names: int = 3
    nav_name_fraction: float = 0.005
    nav_gross_fraction: float = 0.015
    spx_reserve: float | None = None
    cash_buffer: float | None = None
    daily_loss_limit: float | None = None
    squeeze_loss_multiple: float = 2
    margin_stress_multiple: float = 2
    entry_window_seconds: int = 900
    quote_age_seconds: int = 2
    evidence_age_seconds: int = 30
    borrow_age_seconds: int = 1800
    max_borrow_apr: float = 1
    max_spread_bps: float = 100
    depth_fraction: float = 0.1
    stop_fraction: float = 0.2
    hold_sessions: int = 5
    pre_action_exit: bool = True
    max_financial_age_days: int = 200
    max_orders_per_session: int = 20
    entry_order_ttl_seconds: int = 30
    cover_order_ttl_seconds: int = 15
    max_cover_attempts: int = 10
    max_shares_per_order: int = 1000000
    entry_clip_notional: float | None = None
    entry_clip_wait_seconds: int = 20
    entry_max_clips: int = 5
    # Account ladder (ExcessLiquidity / NetLiquidation). RS is the lowest rung:
    # below cushion_halt no RS entry; below cushion_flatten RS flattens. Owner-set;
    # required for live, optional (None) for paper.
    cushion_halt: float | None = None
    cushion_flatten: float | None = None
    premarket_entry_window_seconds: int | None = None
    entry_cutoff_et: str | None = None
    allow_overnight_entries: bool = False
    unknown_ssr_limit: str | None = None

    @property
    def price_unknown_ssr(self):
        return self.split_five and self.unknown_ssr_limit in (NBB_PLUS_CENT, NBB_PLUS_TICK)

    @property
    def tick_pricing(self):
        return self.split_five and self.unknown_ssr_limit == NBB_PLUS_TICK

    @property
    def score_sizing(self):
        return self.version in (SCORED_REPEATS, SPLIT_FIVE)

    @property
    def split_five(self):
        return self.version == SPLIT_FIVE

    def entry_limits(self, score):
        """Normalize tested weights to the owner's existing hard ceilings."""
        weight = score_multiplier(score) if self.score_sizing else 1
        fraction = weight / SCORE_BANDS[-1][1] if self.score_sizing else 1
        return {
            "multiplier": weight,
            "target": min(self.target_notional, self.max_name_notional) * fraction,
            "nav_fraction": self.nav_name_fraction * fraction,
            "depth_fraction": self.depth_fraction * fraction,
        }

    def validate(self):
        if self.unknown_ssr_limit is not None and not self.price_unknown_ssr:
            raise SafetyError("unknown SSR pricing requires the split-open five-session policy")
        if self.split_five and (
            self.hold_sessions != 5 or self.pre_action_exit or self.stop_fraction != 0
            or self.max_names != 1 or self.entry_clip_notional is not None
            or (self.target_notional, self.max_name_notional, self.max_gross_notional) != (10000,) * 3
            or self.nav_name_fraction != 0.005 or self.depth_fraction != 0.1
            or self.max_financial_age_days != 200 or self.entry_window_seconds != 60
            or self.allow_overnight_entries or self.premarket_entry_window_seconds is not None
            or self.entry_cutoff_et != "09:31" or self.entry_order_ttl_seconds > 30
            or self.cover_order_ttl_seconds > 15 or self.max_cover_attempts > 10
            or self.quote_age_seconds > 2 or self.evidence_age_seconds > 30
            or self.borrow_age_seconds > 1800 or self.max_borrow_apr > 1
            or self.max_spread_bps > 100 or (self.cushion_flatten or 0) < 0.4
            or (self.cushion_halt or 0) < 0.5 or (self.spx_reserve or 0) < 2_000_000
            or (self.cash_buffer or 0) < 500_000 or (self.daily_loss_limit or 0) > 1000
        ):
            raise SafetyError("split-open five-session policy or risk limits mismatch")
        if self.score_sizing and (self.max_financial_age_days > 200 or self.depth_fraction > 0.1):
            raise SafetyError("score sizing requires the 200-day and 10% displayed-depth ceilings")
        for name in (
            "target_notional",
            "max_name_notional",
            "max_gross_notional",
            "cash_buffer",
            "spx_reserve",
            "daily_loss_limit",
            "squeeze_loss_multiple",
            "margin_stress_multiple",
            "max_borrow_apr",
            "max_spread_bps",
            "stop_fraction",
        ):
            number(getattr(self, name), name, minimum=0)
        if not 0 < self.depth_fraction <= 1 or (not self.split_five and not 0 < self.stop_fraction <= 1):
            raise SafetyError("invalid depth/stop fraction")
        if (
            not 0 < self.nav_name_fraction <= 0.005
            or not 0 < self.nav_gross_fraction <= 0.015
        ):
            raise SafetyError("NAV limits exceed paper safety envelope")
        for name in (
            "max_names",
            "hold_sessions",
            "max_orders_per_session",
            "entry_window_seconds",
            "quote_age_seconds",
            "evidence_age_seconds",
            "borrow_age_seconds",
            "max_financial_age_days",
        ):
            integer(getattr(self, name), name, minimum=1)
        if (
            self.target_notional > self.max_name_notional
            or self.max_name_notional > 50000
        ):
            raise SafetyError("name limit exceeds paper envelope")
        if self.entry_clip_notional is None:
            if self.max_gross_notional > 150000 or self.max_names > 3:
                raise SafetyError("portfolio limit exceeds paper envelope")
        else:
            number(self.entry_clip_notional, "entry_clip_notional", minimum=0.01)
            if self.entry_clip_notional >= self.target_notional:
                raise SafetyError("clip notional must be smaller than the parent target")
            if self.max_names > 10 or self.max_name_notional > 5000 or self.max_gross_notional > 50000:
                raise SafetyError("portfolio limit exceeds clipped-entry envelope")
            integer(self.entry_clip_wait_seconds, "entry_clip_wait_seconds", minimum=1)
            integer(self.entry_max_clips, "entry_max_clips", minimum=2)
        if self.premarket_entry_window_seconds is not None:
            integer(self.premarket_entry_window_seconds, "premarket entry window seconds", minimum=1)
        entry_cutoff_time(self.entry_cutoff_et)
        if not isinstance(self.allow_overnight_entries, bool):
            raise SafetyError("allow_overnight_entries must be boolean")
        if not isinstance(self.pre_action_exit, bool):
            raise SafetyError("pre_action_exit must be boolean")
        if self.spx_reserve <= 0 or self.daily_loss_limit <= 0:
            raise SafetyError("positive SPX reserve and daily loss limit required")
        if (self.cushion_halt is None) != (self.cushion_flatten is None):
            raise SafetyError("cushion_halt and cushion_flatten are set together")
        if self.cushion_halt is not None:
            halt = number(self.cushion_halt, "cushion_halt")
            flat = number(self.cushion_flatten, "cushion_flatten")
            if not 0 < flat < halt < 1:
                raise SafetyError("cushion ladder needs 0 < flatten < halt < 1")
        if self.squeeze_loss_multiple < 2 or self.margin_stress_multiple < 2:
            raise SafetyError("stress multiples may not be below two")
        for name in (
            "entry_order_ttl_seconds",
            "cover_order_ttl_seconds",
            "max_cover_attempts",
            "max_shares_per_order",
        ):
            integer(getattr(self, name), name, minimum=1)
        return self

    def require_quote_capacity(self, lines):
        if self.entry_clip_notional is None:
            return
        if integer(lines, "quote capacity", minimum=0) < self.max_names:
            raise SafetyError(
                f"{self.max_names} clipped-entry names require at least "
                f"{self.max_names} protected quote lines"
            )

    @property
    def opening_window_seconds(self):
        return 900 if self.premarket_entry_window_seconds is None else self.premarket_entry_window_seconds

    @property
    def digest(self):
        inputs = asdict(self)
        if self.unknown_ssr_limit is None:
            del inputs["unknown_ssr_limit"]  # preserve every existing policy hash
        if self.score_sizing:
            inputs.update(screen=SCREEN_VERSION, score_bands=SCORE_BANDS)
        if self.split_five:
            inputs.update(gateway_rules=FIVE_RULES, cutoff_seconds=300, closing_window_seconds=60)
        if self.premarket_entry_window_seconds is None:
            del inputs["premarket_entry_window_seconds"]
        if self.entry_cutoff_et is None:
            del inputs["entry_cutoff_et"]
        if not self.allow_overnight_entries:
            del inputs["allow_overnight_entries"]
        if self.entry_clip_notional is None:
            for key in ("entry_clip_notional", "entry_clip_wait_seconds", "entry_max_clips"):
                del inputs[key]
        return hashlib.sha256(
            json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()


class Calendar:
    def __init__(self, path=None):
        path = (
            path
            or Path(__file__).resolve().parents[3]
            / "dashboard/cloudflare/reverse-split-live/sessions.json"
        )
        self.rows = json.loads(Path(path).read_text(encoding="utf-8"))["sessions"]
        self.by_day = {row["day"]: row for row in self.rows}
        self.opens = [timestamp(row["open"]) for row in self.rows]

    def for_day(self, day):
        return self.by_day.get(day)

    def next_open_session(self, now):
        """Return the next session only when the preceding close is covered."""
        at = timestamp(now)
        if not self.rows or at < timestamp(self.rows[0]["close"]):
            return None
        index = bisect_right(self.opens, at)
        return self.rows[index] if index < len(self.rows) else None

    def session(self, now):
        at = timestamp(now)
        return next(
            (
                x
                for x in self.rows
                if timestamp(x["open"]) <= at < timestamp(x["close"])
            ),
            None,
        )

    def exit_at(self, entry_at, sessions):
        current = self.session(entry_at)
        if not current:
            raise SafetyError("entry outside regular session")
        index = self.rows.index(current) + sessions - 1
        if index >= len(self.rows):
            raise SafetyError("calendar coverage missing")
        from datetime import timedelta

        return (
            timestamp(self.rows[index]["close"]) - timedelta(seconds=60)
        ).isoformat()

    def next_close_after(self, now):
        """Close of the first session that ends after ``now``'s own session."""
        at = timestamp(now)
        later = [x for x in self.rows if timestamp(x["close"]) > at]
        current = self.session(now)
        if current:
            later = [x for x in later if x is not current]
        if not later:
            raise SafetyError("calendar coverage missing")
        return timestamp(later[0]["close"]).isoformat()

    def before_action(self, action_day):
        previous = [x for x in self.rows if x["day"] < action_day]
        if not previous:
            raise SafetyError("pre-action calendar coverage missing")
        from datetime import timedelta

        return (timestamp(previous[-1]["close"]) - timedelta(seconds=60)).isoformat()
