"""Fixed market snapshots. The Vibe process never imports the Nautilus v2 bindings."""

import hashlib
import json
import re
import subprocess
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal, localcontext
from pathlib import Path
from zoneinfo import ZoneInfo

PERIOD_MS = {"1m": 60_000, "1h": 3_600_000, "1d": 86_400_000}
_OHLC = ("open", "high", "low", "close")
_INSTRUMENT = set(
    "id name symbol venue product base quote unit raw_unit multiplier price_step size_step mark_step min_size "
    "max_size timezone calendar version valid_from valid_until".split()
)
_SERIES = set("start end interval price_type adjustment source coverage sessions factor".split())
_ROW = set(
    "time close_time trade_date open high low close volume raw_volume confirmed published_at available_at "
    "instrument_id price_type adjustment".split()
)


def _validate_metadata(instrument: dict, series: dict) -> None:
    """Only public exchange fields can be included in a project choice or coverage report."""
    if instrument.keys() - _INSTRUMENT or series.keys() - _SERIES:
        raise ValueError("unknown or private market fields")
    fields = {**instrument, **series}
    _validate_sessions(fields.pop("sessions", []))
    factor = fields.pop("factor", {})
    if factor.keys() - {"version", "base_date", "published_at", "effective_at"}:
        raise ValueError("unknown or private factor fields")
    for key, value in (*fields.items(), *factor.items()):
        if key == "timezone" or type(value) is int:
            continue
        if not isinstance(value, str) or not re.fullmatch(r"[\w .+()&-]{1,128}", value):
            raise ValueError("invalid or private market label")


def _validate_sessions(sessions: list[dict]) -> None:
    for session in sessions:
        if session.keys() - {"start", "end", "status", "trade_date"} or (
            "trade_date" in session and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(session["trade_date"]))
        ):
            raise ValueError("unknown or private session fields")


def _encode(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def checksum(value: list) -> str:
    """Hash canonical Catalog rows and callback receipts using the same representation."""
    return hashlib.sha256(_encode(value)).hexdigest()


def _native(path: Path, instrument: dict, series: dict, **kwargs) -> dict:
    from src.config.evidence import v2_paths
    from src.memory.store import find_sensitive

    labels = (*instrument.values(), series["source"], series.get("factor", {}).get("version"))
    if any(isinstance(label, str) and find_sensitive(label) for label in labels):
        raise ValueError("private market label")
    python, root = v2_paths()
    if not Path(python).is_absolute() or (root and not Path(root).is_absolute()):
        raise ValueError("v2 interpreter not configured")
    try:
        completed = subprocess.run(
            [python, "-IB", str(Path(__file__).with_name("v2_catalog.py")), str(path.absolute())],
            cwd=root or None,
            env={},
            capture_output=True,
            timeout=90,
            check=True,
            input=_encode(dict(instrument=instrument, series=series, **kwargs)),
        )
        return json.loads(completed.stdout)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise ValueError("v2 Catalog unavailable") from exc


def _files(path: Path) -> dict:
    return {
        f.relative_to(path).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest()
        for f in sorted((path / "catalog").rglob("*.parquet"))
    }


def _decimal(value: str) -> Decimal:
    if not isinstance(value, str) or len(value) > 39 or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
        raise ValueError("expected nonnegative decimal string")
    return Decimal(value)


def _aligned(value: Decimal, step: Decimal) -> str:
    # Validate before formatting. Rounding to the nearest tick could conceal a mismatch.
    if not step or value % step:
        raise ValueError("value off tick or quantity step")
    return format(value.quantize(step), "f")


def _bar(instrument: dict, series: dict, row: dict, close: int) -> dict:
    mark = series["price_type"] == "mark"
    tick = _decimal(instrument.get("mark_step", "0.00000001") if mark else instrument["price_step"])
    o, h, low, c = prices = [_decimal(row[k]) for k in _OHLC]
    if not 0 < low <= min(o, c) <= max(o, c) <= h:
        raise ValueError("invalid OHLC range")
    volume = None
    if not mark:
        value = _decimal(row["raw_volume"]) * _decimal(instrument["multiplier"])
        if "volume" in row and _decimal(row["volume"]) != value:
            raise ValueError("volume conversion mismatch")
        volume = _aligned(value, _decimal(instrument["size_step"]))
    values = {k: _aligned(p, tick) for k, p in zip(_OHLC, prices)}
    return dict(time=row["time"], close_time=close, volume=volume, **values)


def _gap(gaps: list[dict], start: int, end: int, reason: str) -> None:
    if gaps and gaps[-1]["end"] == start and gaps[-1]["reason"] == reason:
        gaps[-1]["end"] = end
    else:
        gaps.append(dict(start=start, end=end, reason=reason))


def _calendar(instrument: dict, series: dict) -> tuple[dict, list[dict]]:
    """Equities carry the exchange's dated sessions, including exceptional closures."""
    period = PERIOD_MS[series["interval"]]
    start, end = series["start"], series["end"]
    tz = ZoneInfo(instrument["timezone"])
    if (
        not instrument["calendar"]
        or not instrument["version"]
        or not (instrument.get("valid_from", 0) <= start < end <= instrument.get("valid_until", end))
    ):
        raise ValueError("invalid calendar or instrument validity")
    if instrument["product"] == "perpetual":
        return _perpetual_grid(instrument, series, period, tz), []
    return _equity_grid(instrument, series, period, tz)


def _perpetual_grid(instrument: dict, series: dict, period: int, tz: ZoneInfo) -> dict:
    start, end = series["start"], series["end"]
    if start % period or end % period or series["adjustment"] != "na" or instrument["unit"] != instrument["base"]:
        raise ValueError("incompatible perpetual series")
    return {t: (t + period, datetime.fromtimestamp(t / 1000, tz).date().isoformat()) for t in range(start, end, period)}


def _equity_grid(instrument: dict, series: dict, period: int, tz: ZoneInfo) -> tuple[dict, list[dict]]:
    if (
        instrument["product"] != "equity"
        or series["price_type"] != "trade"
        or series["adjustment"] == "na"
        or not series.get("sessions")
    ):
        raise ValueError("expected equity trade sessions")
    return _session_grid(series, period, tz)


def _session_grid(series: dict, period: int, tz: ZoneInfo) -> tuple[dict, list[dict]]:
    start, end = series["start"], series["end"]
    grid, closures = {}, []
    daily: dict[str, int] = {}
    previous = start
    for session in series["sessions"]:
        a, b = session["start"], session["end"]
        if not previous <= a < b <= end:
            raise ValueError("overlapping or out-of-range sessions")
        previous = b
        if session["status"] in ("closed", "halt", "break"):
            closures.append(session)
            continue
        trade_date = datetime.fromtimestamp(a / 1000, tz).date().isoformat()
        if session["status"] != "open" or session.get("trade_date", trade_date) != trade_date:
            raise ValueError("invalid exchange session")
        if series["interval"] == "1d":
            grid[daily.setdefault(trade_date, a)] = (b, trade_date)
        else:
            for t in range(a, b, period):
                grid[t] = (min(t + period, b), trade_date)
    return grid, closures


def _factor_time(series: dict) -> int:
    factor = series.get("factor")
    if series["adjustment"] in ("na", "none") and factor is None:
        return 0
    if (
        series["adjustment"] not in ("forward", "backward")
        or not factor
        or not (factor.get("version") and factor.get("base_date"))
    ):
        raise ValueError("incompatible adjustment or missing factor")
    return max(factor["published_at"], factor["effective_at"])


def _validate_series(instrument: dict, series: dict) -> None:
    _validate_metadata(instrument, series)
    if instrument["id"] != f"{instrument['symbol']}.{instrument['venue']}" or not re.fullmatch(
        r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", instrument["id"]
    ):
        raise ValueError("invalid instrument identity")
    if instrument["product"] == "equity" and (
        _decimal(instrument["multiplier"]) != 1 or instrument["unit"] != "shares"
    ):
        raise ValueError("expected equity volume in shares")
    if not _decimal(instrument["multiplier"]) or series["price_type"] not in ("mark", "trade"):
        raise ValueError("invalid multiplier or series")


def index_rows(rows: list[dict]) -> dict[int, dict]:
    """Reject conflicts before sorting or hashing. JSON distinguishes true from 1."""
    indexed: dict[int, dict] = {}
    for source in rows:
        if source.keys() - _ROW or type(source.get("time")) is not int:
            raise ValueError("invalid or private candle fields")
        t = source["time"]
        if t in indexed and _encode(indexed[t]) != _encode(source):
            raise ValueError(f"conflicting candles at {t}")
        indexed[t] = source
    return indexed


def _missing(row: dict | None, mark: bool) -> str | None:
    if row is None:
        return "missing"
    if row.get("confirmed") is not True:
        return "unconfirmed"
    if not mark and row.get("raw_volume") is None:
        return "missing_volume"
    if any(type(row[k]) is not int for k in ("published_at", "available_at") if k in row):
        return "unknown_availability"
    return None


def _candles(instrument: dict, series: dict, indexed: dict) -> tuple[list, list, dict]:
    mark = series["price_type"] == "mark"
    grid, closures = _calendar(instrument, series)
    factor_time = _factor_time(series)
    bars, details = [], []
    gaps: list[dict] = []
    for t, (close, trade_date) in grid.items():
        row = indexed.pop(t, None)
        if reason := _missing(row, mark):
            _gap(gaps, t, close, reason)
            continue
        expected = dict(
            instrument_id=instrument["id"],
            price_type=series["price_type"],
            close_time=close,
            adjustment=series["adjustment"],
            trade_date=trade_date,
        )
        if any(row.get(key, value) != value for key, value in expected.items()):
            raise ValueError(f"wrong candle identity at {t}")
        # Preserve all digits during the multiplication, including sub-step residuals.
        with localcontext() as context:
            context.prec = 96
            bars.append(_bar(instrument, series, row, close))
        published = row.get("published_at", None if "available_at" in row else close)
        available = max(close, published or close, row.get("available_at", close), factor_time)
        if available > close:
            _gap(gaps, t, close, "unavailable_at_close")
        details.append(
            dict(
                time=t,
                trade_date=trade_date,
                close_time=close,
                available_at=available,
                published_at=published,
                raw_volume=None if mark else row["raw_volume"],
            )
        )
    if indexed:
        raise ValueError("candle outside calendar")
    return bars, details, dict(expected=len(grid), closures=closures, gaps=gaps)


def publish(
    path: Path, instrument: dict, series: dict, rows: list[dict], *, native: Callable[..., dict] = _native
) -> dict:
    """Write and round-trip an unpublished staging directory. The caller seals its manifest."""
    _validate_series(instrument, series)
    indexed = index_rows(rows)
    duplicates = len(rows) - len(indexed)
    bars, details, quality = _candles(instrument, series, indexed)
    coverage = series.get("coverage", "complete")
    if coverage not in ("complete", "partial", "unavailable", "unknown"):
        raise ValueError("invalid coverage")
    if coverage != "complete":
        _gap(quality["gaps"], series["start"], series["end"], coverage)
    restored = native(path, instrument, series, rows=bars)
    if restored["bars"] != bars:
        raise ValueError("v2 Catalog round trip mismatch")
    (path / "details.json").write_bytes(_encode(details))
    return dict(
        **quality,
        actual=len(bars),
        duplicates=duplicates,
        checksum=checksum(bars),
        identity_checksum=checksum([instrument, series]),
        details_checksum=checksum(details),
        files=_files(path),
    )


def verify_files(path: Path, metadata: dict) -> bytes:
    """Verify all sealed artifacts without loading Nautilus or starting a replay."""
    raw = (path / "details.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != metadata["details_checksum"] or _files(path) != metadata["files"]:
        raise ValueError("v2 Catalog checksum mismatch")
    return raw


def read(path: Path, instrument: dict, series: dict, metadata: dict, start: int, end: int, cutoff: int) -> dict:
    """Read [start, end) at one decision cutoff; the engine can only receive bars known at close."""
    if checksum([instrument, series]) != metadata["identity_checksum"]:
        raise ValueError("snapshot identity mismatch")
    raw = verify_files(path, metadata)
    visible = {d["time"]: d for d in json.loads(raw) if start <= d["time"] < end and d["available_at"] <= cutoff}
    eligible = {t for t, d in visible.items() if d["available_at"] <= d["close_time"]}
    result = _native(path, instrument, series, replay=sorted(eligible))
    if checksum(result["bars"]) != metadata["checksum"]:
        raise ValueError("v2 Catalog values changed")
    expected = [b for b in result["bars"] if b["time"] in eligible]
    if result["engine"] != expected:
        result.setdefault("engine_error", "v2 delivery values, timing or order mismatch")
    result["bars"] = [visible[b["time"]] | b for b in result["bars"] if b["time"] in visible]
    result["engine"] = [visible.get(b["time"], {}) | b for b in result["engine"]]
    result["coverage"] = {key: metadata[key] for key in ("expected", "actual", "duplicates", "closures")}
    result["gaps"] = _gaps_in(metadata["gaps"], start, end)
    return result


def _gaps_in(gaps: list[dict], start: int, end: int) -> list[dict]:
    return [
        dict(gap, start=max(gap["start"], start), end=min(gap["end"], end))
        for gap in gaps
        if gap["end"] > start and gap["start"] < end
    ]
