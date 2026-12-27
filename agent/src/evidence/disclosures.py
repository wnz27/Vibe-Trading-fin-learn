"""Publication and decision times for versioned news and financial facts."""

import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from urllib.parse import parse_qsl, urlsplit
from zoneinfo import ZoneInfo

from src.memory.store import find_sensitive
from src.nautilus_daily.contract import require

FACT = ("issuer", "period", "metric", "unit")
KINDS = ("news", "fundamentals")


def prepare(kind: str, scope: dict, rows: list[dict]) -> list[dict]:
    """Deduplicate each public edition without moving revisions back to first publication."""
    require(
        scope.keys() <= {"source", "coverage", "start", "end", "limitation", "actual_start", "actual_end"}
        and all(
            isinstance(v, str) and not find_sensitive(v) and re.fullmatch(r"[\w .(),+-]{1,180}", v)
            for v in (scope["source"], scope.get("limitation", "none"))
        ),
        "Unknown or private event coverage",
    )
    require(
        kind in KINDS
        and scope["coverage"] in ("complete", "partial", "unavailable", "unknown")
        and type(scope["start"]) is type(scope["end"]) is int
        and scope["start"] < scope["end"]
        and scope["source"],
        "Invalid event source or coverage",
    )
    if "actual_start" in scope or "actual_end" in scope:
        start, end = scope.get("actual_start"), scope.get("actual_end")
        require(
            type(start) is type(end) is int
            and scope["start"] <= start < end <= scope["end"]
            and scope["coverage"] != "unavailable"
            and (scope["coverage"] != "complete" or (start, end) == (scope["start"], scope["end"])),
            "Contradictory disclosure coverage",
        )
    require(scope["coverage"] != "unavailable" or not rows, "Unavailable source returned records")
    editions: dict[tuple, dict] = {}
    for original in rows:
        row = original.copy()
        allowed = {
            "id",
            "published_at",
            "available_at",
            "collected_at",
            "url",
            "source_timezone",
            "occurred_at",
            "published_date",
        }
        allowed.update(("title", "summary") if kind == "news" else (*FACT, "value"))
        require(
            row.keys() <= allowed and row["id"] and all(type(v) in (str, int, type(None)) for v in row.values()),
            "Unknown or private disclosure fields",
        )
        for value in row.values():
            if isinstance(value, str):
                require(
                    not find_sensitive(value) and not re.search(r"(?:^|\s)(?:/|[A-Za-z]:\\)", value),
                    "Sensitive disclosure",
                )
        require(
            all(type(row[k]) is int for k in ("collected_at", "occurred_at") if k in row), "Invalid observation time"
        )
        if "url" in row:
            url = urlsplit(row["url"])
            require(
                url.scheme == "https"
                and url.hostname
                and not url.username
                and not url.password
                and not any(
                    re.search(r"token|secret|signature|password|api[_-]?key", key, re.I)
                    for key, _ in parse_qsl(url.query)
                ),
                "Invalid evidence URL",
            )
        if kind == "news":
            require(row.get("title") and row.get("url"), "Missing news source")
        else:
            require(all(row[k] for k in FACT) and Decimal(row["value"]).is_finite(), "Invalid financial fact")
        public = row.get("published_at")
        if "published_date" in row:
            day = date.fromisoformat(row["published_date"]) + timedelta(days=1)
            zone = row.get("source_timezone")
            public = int(datetime.combine(day, time(), ZoneInfo(zone)).timestamp() * 1000) if zone else None
        row["published_at"] = public
        available = row.get("available_at", public)
        row["available_at"] = max(public, available) if type(public) is int and type(available) is int else None
        key = (*_identity(kind, row), public, row["available_at"])
        prior = editions.setdefault(key, row)
        require(
            {k: v for k, v in prior.items() if k != "collected_at"}
            == {k: v for k, v in row.items() if k != "collected_at"},
            "Conflicting event edition",
        )
    return sorted(editions.values(), key=lambda r: (r["published_at"] or 0, r["id"]))


def _identity(kind: str, row: dict) -> tuple:
    return (row["id"],) if kind == "news" else tuple(row[k] for k in FACT)


def changes(kind: str, scope: dict, prior: list[dict], rows: list[dict]) -> dict:
    """Report the public fields and availability interval affected by a disclosure revision."""
    fields = ("title", "summary", "url") if kind == "news" else ("value", "url")
    old = {_identity(kind, row): row for row in prior}
    changed: set[str] = set()
    start = scope["end"]

    def editions(records: list[dict]) -> dict:
        return {tuple(sorted((k, v) for k, v in r.items() if k != "collected_at")): r for r in records}

    before, after = editions(prior), editions(rows)
    for key in after.keys() - before.keys():
        row = after[key]
        previous = old.get(_identity(kind, row), {})
        changed.update(k for k in fields if row.get(k) != previous.get(k))
        start = min(start, row["available_at"] if row["available_at"] is not None else scope["start"])
    if start >= scope["end"] or before.keys() - after.keys():
        start = scope["start"]
        changed.add("coverage")
    return dict(start=max(scope["start"], start), end=scope["end"], fields=sorted(changed or {"availability"}))


def visible(data: dict, rows: list[dict], cutoff: int) -> dict:
    """Return only eligible editions. Unknown time cannot establish an empty result."""
    scope = data["identity"]["series"]
    coverage = scope["coverage"]
    selected: dict[tuple, dict] = {}
    first: dict[tuple, int] = {}
    for row in rows:
        if row["available_at"] is None:
            coverage = "unknown"
            continue
        key = _identity(data["kind"], row)
        first.setdefault(key, row["published_at"])
        if row["available_at"] <= cutoff:
            selected[key] = dict(row, first_published_at=first[key])
    return dict(
        scope,
        kind=data["kind"],
        snapshot_id=data["id"],
        coverage=coverage,
        records=list(selected.values()),
        **data["identity"]["revision"],
    )
