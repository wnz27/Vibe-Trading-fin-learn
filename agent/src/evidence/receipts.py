"""Check the sealed daily simulation receipt before indexing any links."""

from datetime import date, datetime
import re

from .catalog import checksum
from .store import EvidenceStore
from src.nautilus_daily.contract import BINDING, digest, fingerprint, require, validate, validate_binding

PARAMS = set("volume body wick_filter funding_filter parts take fixed_rate taker impact capital".split())
DECIMAL = re.compile(r"-?\d+(?:\.\d+)?")


def validate_run(store: EvidenceStore, project: str, summary: dict, run: dict) -> dict:
    """Allow only simulation references and exact OHLCV callback values."""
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
    inputs = {r["purpose"]: r for r in run["inputs"]}
    require(
        len(inputs) == len(run["inputs"]) and set(inputs) == {"trade", "mark", "warmup", "book", "funding"},
        "Missing or ambiguous frozen input",
    )
    start, end = inputs["trade"]["start"], inputs["trade"]["end"]
    require(end == int(datetime.fromisoformat(summary["period_end"]).timestamp() * 1000), "Wrong research day")
    instrument = store.get(project, inputs["trade"]["snapshot_id"])["identity"]["instrument"]
    require(
        instrument["base"] + instrument["quote"] == summary["symbol"]
        and instrument["venue"] == "OKX"
        and instrument["product"] == "perpetual",
        "Wrong simulation instrument",
    )
    for name, entry in inputs.items():
        require(set(entry) == {"snapshot_id", "purpose", "start", "end", "checksum"}, "Invalid input fields")
        data = store.get(project, entry["snapshot_id"])
        obj, meta = data["identity"], data["metadata"]
        series = obj["series"]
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
                and entry["start"] == start
                and entry["end"] == end + 1,
                "Invalid auxiliary input",
            )
            continue
        require(
            data["kind"] == "catalog"
            and not meta["gaps"]
            and entry["checksum"] == meta["checksum"]
            and series["price_type"] == ("mark" if name == "mark" else "trade")
            and series["interval"] == ("1h" if name == "warmup" else "1m")
            and (entry["end"] == start if name == "warmup" else (entry["start"], entry["end"]) == (start, end)),
            "Incomplete or inconsistent replay input",
        )
    require(checksum(run["engine_bars"]) == inputs["trade"]["checksum"], "Replay input checksum mismatch")
    for key, fields in (("fills", ("price", "before", "after")), ("positions", ("quantity",))):
        for record in run[key]:
            allowed = {"time", *fields} if key == "positions" else {"time", "sequence", *fields}
            require(
                set(record) == allowed
                and type(record["time"]) is int
                and (start < record["time"] if key == "fills" else start <= record["time"])
                and record["time"] <= end
                and all(DECIMAL.fullmatch(record[f]) for f in fields),
                "Invalid portfolio reference",
            )
    sequence = [f["sequence"] for f in run["fills"]]
    require(
        all(type(i) is int and i >= 0 for i in sequence) and sequence == sorted(set(sequence)), "Invalid fill sequence"
    )
    day_start = int(datetime.fromisoformat(summary["period_start"]).timestamp() * 1000)
    fills = [f for f in run["fills"] if day_start < f["time"] <= end]
    span = summary["event_range"]
    require(
        len(fills) == summary["fills"] and all(span and span[0] <= f["sequence"] <= span[1] for f in fills),
        "Fill references do not match simulation summary",
    )
    return dict(
        summary=digest(summary),
        fingerprint=fingerprint(summary),
        run_id=run["run_id"],
        path_id=run["path_id"],
        freeze_id=run["freeze_id"],
        series_id=summary["series_id"],
        study_date=summary["research_date"],
        revision=summary["revision"],
        inputs=run["inputs"],
        cutoff=end,
    )
