"""Read the desk's manual shortable-security export, with a point-in-time cutoff."""

from __future__ import annotations

import csv
import re
from datetime import date

from .common import ET, number, parse_timestamp

HEADER_ALIASES = {
    "symbol": ("symbol",),
    "currency": ("currency",),
    "qty": ("shortable_qty", "available"),
    "rate": ("fee_rate", "indicative_rate"),
    "lenders": ("lenders",),
    "as_of": ("as_of",),
}
FILE_PATTERN = re.compile(r"ibkr_shortable_(\d{4}-\d{2}-\d{2})\.csv", re.IGNORECASE)


def read_borrow_file(path, file_day, cutoff):
    rows = {}
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle, strict=True)
        names = {name.strip().lower(): name for name in reader.fieldnames or ()}
        main = {
            role: next((names[alias] for alias in aliases if alias in names), None)
            for role, aliases in HEADER_ALIASES.items()
        }
        missing = [role for role, name in main.items() if not name]
        if missing or len(names) != len(reader.fieldnames or ()):
            raise ValueError(
                f"{path.name}: malformed borrow CSV headers; missing or duplicate columns ({', '.join(missing)})"
            )
        for index, row in enumerate(reader, start=2):
            try:
                if None in row:
                    raise ValueError("unexpected extra CSV field")
                values = {role: row[name].strip() for role, name in main.items()}
                symbol = values["symbol"].upper()
                currency = values["currency"].upper()
                qty, rate, lenders = (
                    number(value)
                    for value in (
                        values["qty"],
                        values["rate"].removesuffix("%"),
                        values["lenders"],
                    )
                )
                if not re.fullmatch(
                    r"[A-Z0-9][A-Z0-9./ -]{0,19}", symbol
                ) or not re.fullmatch(r"[A-Z]{3}", currency):
                    raise ValueError("invalid symbol or currency")
                if (
                    qty is None
                    or qty < 0
                    or not qty.is_integer()
                    or rate is None
                    or lenders is None
                    or lenders < 0
                    or not lenders.is_integer()
                ):
                    raise ValueError(
                        "invalid quantity, annual percentage, or lender count"
                    )
                raw_date = values["as_of"]
                dated = parse_timestamp(raw_date) if len(raw_date) != 10 else None
                as_of = (
                    dated.astimezone(ET).date()
                    if dated
                    else date.fromisoformat(raw_date)
                )
                if as_of > file_day:
                    raise ValueError("as_of is after the export filename date")
                recall = (row.get(names.get("recalled")) or "").strip().lower()
                if recall not in {"", "true", "false", "yes", "no", "1", "0"}:
                    raise ValueError("invalid optional recalled value")
                if currency != "USD" or (dated and dated > cutoff):
                    continue
                if symbol in rows:
                    raise ValueError(f"multiple USD records for {symbol}")
                rows[symbol] = {
                    "symbol": symbol,
                    "as_of": as_of.isoformat(),
                    "shortable_qty": int(qty),
                    "fee_rate_annual_pct": rate,
                    "lenders": int(lenders),
                    "source_file": path.name,
                    "recalled": recall in {"true", "yes", "1"},
                }
            except (AttributeError, ValueError) as exc:
                raise ValueError(
                    f"{path.name}:{index}: malformed borrow row: {exc}"
                ) from exc
    return rows


def load_borrow(root, config, cutoff):
    latest = cutoff.astimezone(ET).date()
    versions = []
    for path in root.glob(config["borrow"]["csv_glob"]):
        match = FILE_PATTERN.fullmatch(path.name)
        if not match:
            raise ValueError(f"{path.name}: expected ibkr_shortable_YYYY-MM-DD.csv")
        vintage = date.fromisoformat(match[1])
        if vintage <= latest:
            versions.append((vintage, path))
    if not versions:
        return {}, {"as_of": None, "stale": True, "rows": 0}
    file_date, path = max(versions)
    try:
        source = read_borrow_file(path, file_date, cutoff)
    except (csv.Error, UnicodeError) as exc:
        raise ValueError(f"{path.name}: malformed borrow CSV: {exc}") from exc
    age = config["borrow_max_age_days"]
    current = {
        symbol: info
        for symbol, info in source.items()
        if (latest - date.fromisoformat(info["as_of"])).days <= age
    }
    return current, {
        "as_of": file_date.isoformat(),
        "stale": (latest - file_date).days > age or not current,
        "rows": len(current),
    }
