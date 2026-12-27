"""Check the sealed daily simulation receipt before indexing any links."""

from datetime import date, datetime
import re

from .catalog import checksum
from .store import EvidenceStore
from src.nautilus_daily.contract import BINDING, digest, fingerprint, require, validate, validate_binding

PARAMS = set("volume body wick_filter funding_filter parts take fixed_rate taker impact capital".split())
DECIMAL = re.compile(r"-?\d+(?:\.\d+)?")


def _validate_identity(summary: dict, run: dict) -> None:
    require(summary.get("mode") == "simulation" and summary.get("status") == "complete", "Expected complete simulation")
    binding = {k: summary[k] for k in BINDING}
    validate_binding(binding, summary["series_id"])
    validate(summary, binding, date.fromisoformat(summary["research_date"]), summary["revision"])
    require(
        set(run)
        == {
            "run_id",
            "path_id",
            "freeze_id",
            "engine",
            "strategy_version",
            "parameters",
            "inputs",
            "fills",
            "positions",
            "engine_bars",
        },
        "Private or missing run fields",
    )
    require(
        all(run[k] == summary[k] for k in ("run_id", "path_id", "freeze_id", "strategy_version"))
        and summary["engine_version"] == run["engine"],
        "Unverified run identity",
    )
    require(
        run["parameters"].keys() <= PARAMS
        and all(
            type(v) in (bool, int, type(None)) or isinstance(v, str) and DECIMAL.fullmatch(v)
            for v in run["parameters"].values()
        ),
        "Invalid simulation parameters",
    )


def _validate_market(data: dict, entry: dict, start: int, end: int) -> None:
    series, meta = data["identity"]["series"], data["metadata"]
    name = entry["purpose"]
    require(
        data["kind"] == "catalog"
        and not meta["gaps"]
        and entry["checksum"] == meta["checksum"]
        and series["price_type"] == ("mark" if name == "mark" else "trade")
        and series["interval"] == ("1h" if name == "warmup" else "1m")
        and (entry["end"] == start if name == "warmup" else (entry["start"], entry["end"]) == (start, end)),
        "Incomplete or inconsistent replay input",
    )


def _validate_input(data: dict, entry: dict, instrument: dict, start: int, end: int) -> None:
    obj, name = data["identity"], entry["purpose"]
    series = obj["series"]
    require(set(entry) == {"snapshot_id", "purpose", "start", "end", "checksum"}, "Invalid input fields")
    require(
        obj["instrument"] == instrument
        and entry["start"] == series["start"]
        and entry["end"] == series["end"]
        and entry["start"] < entry["end"],
        "Out-of-bounds input",
    )
    if name in ("book", "funding"):
        require(
            obj["kind"] == name
            and obj["checksum"] == entry["checksum"]
            and (entry["start"], entry["end"]) == (start, end + 1),
            "Invalid auxiliary input",
        )
    else:
        _validate_market(data, entry, start, end)


def _verify_replay(store: EvidenceStore, project: str, summary: dict, run: dict) -> tuple[int, int]:
    inputs = {r["purpose"]: r for r in run["inputs"]}
    require(
        len(inputs) == len(run["inputs"]) and set(inputs) == {"trade", "mark", "warmup", "book", "funding"},
        "Missing or ambiguous frozen input",
    )
    start, end = inputs["trade"]["start"], inputs["trade"]["end"]
    instrument = store.get(project, inputs["trade"]["snapshot_id"])["identity"]["instrument"]
    require(
        instrument["base"] + instrument["quote"] == summary["symbol"]
        and instrument["venue"] == "OKX"
        and instrument["product"] == "perpetual",
        "Wrong simulation instrument",
    )
    for entry in inputs.values():
        _validate_input(store.get(project, entry["snapshot_id"]), entry, instrument, start, end)
    require(checksum(run["engine_bars"]) == inputs["trade"]["checksum"], "Replay input checksum mismatch")
    return start, end


def _validate_portfolio(run: dict, start: int, end: int) -> None:
    for key, fields in (("fills", ("price", "before", "after")), ("positions", ("quantity",))):
        allowed = {"time", *fields} if key == "positions" else {"time", "sequence", *fields}
        first = start + 1 if key == "fills" else start
        for record in run[key]:
            require(
                set(record) == allowed
                and type(record["time"]) is int
                and first <= record["time"] <= end
                and all(DECIMAL.fullmatch(record[f]) for f in fields),
                "Invalid portfolio reference",
            )


def _validate_fills(run: dict, summary: dict, day_start: int, cutoff: int) -> None:
    sequence = [f["sequence"] for f in run["fills"]]
    require(
        all(type(i) is int and i >= 0 for i in sequence) and sequence == sorted(set(sequence)), "Invalid fill sequence"
    )
    fills = [f for f in run["fills"] if day_start < f["time"] <= cutoff]
    span = summary["event_range"]
    require(
        len(fills) == summary["fills"] and all(span and span[0] <= f["sequence"] <= span[1] for f in fills),
        "Fill references do not match simulation summary",
    )


def validate_run(store: EvidenceStore, project: str, summary: dict, run: dict) -> dict:
    """Verify the whole replay but index only inputs used through the research day."""
    _validate_identity(summary, run)
    start, end = _verify_replay(store, project, summary, run)
    _validate_portfolio(run, start, end)
    day_start = int(datetime.fromisoformat(summary["period_start"]).timestamp() * 1000)
    cutoff = int(datetime.fromisoformat(summary["period_end"]).timestamp() * 1000)
    require(start <= day_start < cutoff <= end, "Wrong research day")
    _validate_fills(run, summary, day_start, cutoff)
    # Auxiliary inputs include the boundary itself. Their intervals are half-open.
    inputs = []
    for item in run["inputs"]:
        stop = cutoff + 1 if item["purpose"] in ("book", "funding") else cutoff
        inputs.append(dict(item, end=min(item["end"], stop)))
    return dict(
        summary=digest(summary),
        fingerprint=fingerprint(summary),
        run_id=run["run_id"],
        path_id=run["path_id"],
        freeze_id=run["freeze_id"],
        series_id=summary["series_id"],
        study_date=summary["research_date"],
        revision=summary["revision"],
        inputs=inputs,
        cutoff=cutoff,
    )
