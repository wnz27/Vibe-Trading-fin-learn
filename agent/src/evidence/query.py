"""Read-only evidence navigation from a verified project revision."""

from src.nautilus_daily.contract import Invalid, digest, fingerprint, require
from src.projects.shared import get_store
from src.projects.models import NoteRevision

from .catalog import PERIOD_MS
from .store import EvidenceStore


def _summary(note: NoteRevision) -> dict | None:
    if note.is_nautilus_review:
        evidence = note.evidence[0]
        summary = evidence.get("summary")
        if (
            summary
            and summary.get("mode") == evidence.get("mode") == "simulation"
            and evidence.get("fingerprint") == fingerprint(summary)
        ):
            return summary
    return None


def _filings(project: str, links: dict) -> list[str]:
    projects = get_store()
    if "filed_reference" in links:
        ref = links["filed_reference"]
        return [ref] if projects.filed_revision(ref)[0].project_id == project else []
    matches = []
    for latest in projects.list_notes(project):
        for note in projects.revisions(latest.note_id):
            summary = _summary(note)
            if summary and digest(summary) == links["summary"] and note.filed_reference:
                verified, _ = projects.filed_revision(note.filed_reference)
                if verified.project_id == project:
                    matches.append(note.filed_reference)
    return matches


def _intervals(store: EvidenceStore, data: dict, links: dict) -> list[dict]:
    entry = next(i for i in links["inputs"] if i["snapshot_id"] == data["id"])
    if entry["purpose"] != "research":
        return [entry]
    ranges = entry.get("ranges")
    if ranges is None:
        # Original receipts used the entire source window, including gaps.
        ranges = store.research_ranges(data, links["cutoff"])
    return [dict(snapshot_id=data["id"], purpose="research", **span) for span in ranges]


def references(store: EvidenceStore, project: str, key: str, start: int, end: int) -> list[dict]:
    """Resolve exact current-project revisions, never deriving a report from its date."""
    data = store.get(project, key)
    result: list[dict] = []
    matches = store.find(project, link={"inputs": [{"snapshot_id": key}]})
    citations = store.find(project, kind="experiment", link={"citations": [{"snapshot_id": key}]})
    for receipt in {m["id"]: m for m in matches + citations}.values():
        links = receipt["links"]
        if receipt["kind"] == "experiment":
            report = get_store().get_revision(links["report_revision"])
            require(
                report and report.project_id == project and report.identity_hash == links["report_hash"],
                "Invalid experiment revision",
            )
            extra = {
                k: links[k]
                for k in (
                    "experiment_id",
                    "revision",
                    "run_id",
                    "freeze_id",
                    "original_run_id",
                    "report_revision",
                    "cutoff",
                )
            }
            for item in links["inputs"] + links["citations"]:
                if item["snapshot_id"] == key and item["start"] < end and start < item["end"]:
                    result.extend(
                        dict(
                            snapshot_id=key,
                            purpose=item["purpose"],
                            start=item["start"],
                            end=item["end"],
                            filed_reference=links["source_reference"],
                            path_id=path,
                            **extra,
                        )
                        for path in item.get("paths", [""])
                    )
            continue
        spans = [s for s in _intervals(store, data, links) if s["start"] < end and start < s["end"]]
        if not spans:
            continue
        extra = {}
        if receipt["kind"] == "run":
            (run,) = store.records(receipt)
            extra = {k: run[k] for k in ("run_id", "path_id", "strategy_version", "freeze_id")}
        for ref in _filings(project, links) or ([""] if extra else []):
            result.extend(dict(span, filed_reference=ref, cutoff=links["cutoff"], **extra) for span in spans)
    return result


def _choice(data: dict, frozen: set[str]) -> dict:
    identity = data["identity"]
    series = identity["series"].copy()
    if factor := series.get("factor"):
        series.update(factor_version=factor["version"], base_date=factor["base_date"])
    series.pop("sessions", None)
    return dict(snapshot_id=data["id"], in_run=data["id"] in frozen, instrument=identity["instrument"], series=series)


def _same_run(matches: list[dict]) -> dict | None:
    """Several study days can cite the same complete, immutable run."""
    if len({m["identity"]["checksum"] for m in matches}) != 1:
        return None
    return max(matches, key=lambda m: m["links"]["cutoff"])


def _portfolio(store: EvidenceStore, receipt: dict, start: int, through: int) -> dict:
    (run,) = store.records(receipt)
    run["inputs"] = receipt["links"]["inputs"]
    run["fills"] = [f for f in run["fills"] if start < f["time"] <= through]
    run["positions"] = [p for p in run["positions"] if start <= p["time"] <= through]
    return run


def _check_delivery(view: dict, received: list[dict], cutoff: int) -> None:
    original = [r for r in received if view["start"] <= r["time"] < view["end"] and r["close_time"] <= cutoff]
    if len(original) != len(view["engine"]) or any(
        not row.items() <= delivered.items() for row, delivered in zip(original, view["engine"])
    ):
        view["engine_error"] = "v2 replay differs from the original input receipt"
        view["original_engine"] = original


def _run(store: EvidenceStore, project: str, receipt: dict, view: dict) -> dict:
    links = receipt["links"]
    start, end = view["start"], view["end"]
    cutoff = min(view["cutoff"], links["cutoff"])
    run = _portfolio(store, receipt, start, min(end, cutoff))
    run["observations"] = {}
    received = run.pop("engine_bars")
    for item in run["inputs"]:
        data = store.get(project, item["snapshot_id"])
        if item["purpose"] in ("book", "funding"):
            run["observations"][item["purpose"]] = [
                r for r in store.records(data) if start <= r["time"] < end and r["available_at"] <= cutoff
            ]
        if item["purpose"] == "trade" and item["snapshot_id"] == view["snapshot_id"]:
            _check_delivery(view, received, cutoff)
    return dict(run, **{k: links[k] for k in ("series_id", "study_date", "revision")})


def _events(store: EvidenceStore, project: str, receipt: dict, view: dict) -> list[dict]:
    key, start, end, cutoff = (view[k] for k in ("snapshot_id", "start", "end", "cutoff"))
    events = []
    if key == view["origin"]:
        studies = [receipt] if receipt["kind"] == "research" else []
    else:
        studies = store.find(project, kind="research", link={"inputs": [{"snapshot_id": key}]})
    for study in studies:
        for item in study["links"]["inputs"][1:]:
            event = store.read_events(project, item["snapshot_id"], cutoff)
            if event["end"] <= start or event["start"] >= end:
                continue
            events.append(dict(event, purpose=item["purpose"]))
    return events


def _impact(store: EvidenceStore, project: str, view: dict, choices: dict, end: int) -> None:
    start, key = view["start"], view["snapshot_id"]
    if start >= end:
        return
    view["references"] = references(store, project, key, start, end)
    if previous := view.get("previous"):
        changes = view["changes"]
        if previous not in choices:
            view.pop("previous")
        else:
            a, b = max(changes["start"], start), min(changes["end"], end)
            if a < b:
                view["references"].extend(references(store, project, previous, a, b))


def _choices(store: EvidenceStore, project: str, receipt: dict) -> tuple[str, dict]:
    links = receipt["links"]
    inputs = links["inputs"]
    frozen = {i["snapshot_id"] for i in inputs} if receipt["kind"] == "run" else set()
    origin = next(i for i in inputs if i["purpose"] == "trade") if frozen else inputs[0]
    choices = {m["id"]: _choice(m, frozen) for m in store.find(project, kind="catalog")}
    for key in frozen.intersection(choices):
        series = choices[key]["series"]
        series["end"] = min(series["end"], links["cutoff"])
    return origin["snapshot_id"], choices


def _market(store: EvidenceStore, project: str, view: dict, series: dict) -> None:
    start, end, cutoff = view["start"], view["end"], view["cutoff"]
    result = store.read_market(
        project, view["snapshot_id"], start, end, min(cutoff, series["end"]) if view["in_run"] else cutoff
    )
    if series["end"] < result["series"]["end"]:
        # A backfilled day uses a complete prefix of a longer, gap-free simulation.
        count = (series["end"] - series["start"]) // PERIOD_MS[series["interval"]]
        result["coverage"].update(expected=count, actual=count)
        if end > series["end"]:
            result["gaps"] = [g for g in result["gaps"] if g["end"] <= series["end"]]
            result["gaps"].append(dict(start=max(start, series["end"]), end=end, reason="outside_snapshot"))
    view.update(result, series=series, cutoff=cutoff)


def _selection(store: EvidenceStore, project: str, receipt: dict, view: dict, choices: dict) -> dict:
    key, origin = view["snapshot_id"], view["origin"]
    source, target = choices[origin]["series"], choices[key]["series"]
    start, end = view["start"], view["end"]
    incompatible = [k for k in ("interval", "price_type", "adjustment") if target[k] != source[k]]
    if incompatible and not view["in_run"]:
        return dict(
            view,
            bars=[],
            engine=[],
            gaps=[dict(start=start, end=end, reason="incompatible: " + ", ".join(incompatible))],
        )
    _market(store, project, view, target)
    if view["in_run"]:
        view["run"] = _run(store, project, receipt, view)
        end = min(end, target["end"])
    elif key != origin:
        matches = store.find(project, kind="run", link={"inputs": [{"snapshot_id": key, "purpose": "trade"}]})
        if match := _same_run(matches):
            view["run"] = _run(store, project, match, view)
    view["events"] = _events(store, project, receipt, view)
    _impact(store, project, view, choices, end)
    return view


def filing_receipt(store: EvidenceStore, note: NoteRevision) -> dict:
    """Resolve the single authorized P2 receipt behind a project revision."""
    project, ref = note.project_id, note.filed_reference
    if note.is_nautilus_review:
        summary = _summary(note)
        if not summary:
            return dict(status="unlinked", reason="Missing or unverified simulation summary")
        receipts = store.find(project, kind="run", link=dict(summary=digest(summary)))
    else:
        receipts = store.find(project, kind="research", link=dict(filed_reference=ref))
    if len(receipts) != 1:
        return dict(status="unlinked", reason="Ambiguous evidence" if receipts else "Missing frozen evidence")
    (receipt,) = receipts
    return receipt


def review(
    store: EvidenceStore,
    note: NoteRevision,
    snapshot_id: str | None = None,
    start: int | None = None,
    end: int | None = None,
    cutoff: int | None = None,
) -> dict:
    """Pin by original summary digest or an explicit independent research citation."""
    receipt = filing_receipt(store, note)
    if "status" in receipt:
        return receipt
    project, ref = note.project_id, note.filed_reference
    links = receipt["links"]
    origin, choices = _choices(store, project, receipt)
    key = snapshot_id or origin
    require(origin in choices and key in choices, "Missing snapshot or permission")
    source = choices[origin]["series"]
    start = source["start"] if start is None else start
    end = source["end"] if end is None else end
    cutoff = links["cutoff"] if cutoff is None else cutoff
    require(start < end, "Invalid query range")
    view: dict = dict(
        status="linked",
        filed_reference=ref,
        origin=origin,
        choices=list(choices.values()),
        start=start,
        end=end,
        cutoff=cutoff,
        run=None,
        references=[],
        events=[],
        **choices[key],
    )
    return _selection(store, project, receipt, view, choices)


def run_details(
    store: EvidenceStore, project: str, run_id: str, path_id: str, freeze_id: str, sequence: int | None = None
) -> dict:
    """Locate a simulation event and its received candle by immutable upstream identifiers."""
    matches = store.find(project, kind="run", link=dict(run_id=run_id, path_id=path_id, freeze_id=freeze_id))
    receipt = _same_run(matches)
    if receipt is None:
        raise Invalid("Missing or ambiguous simulation receipt")
    run = _portfolio(store, receipt, 0, receipt["links"]["cutoff"])
    for item in run["inputs"]:
        store.get(project, item["snapshot_id"])
    trade = next(item for item in run["inputs"] if item["purpose"] == "trade")
    bars = run.pop("engine_bars")
    if sequence is not None:
        run["fills"] = [f for f in run["fills"] if f["sequence"] == sequence]
        require(len(run["fills"]) == 1, "Missing fill")
        at = run["fills"][0]["time"]
        run["bar"] = next(b for b in bars if b["time"] < at <= b["close_time"])
        matches = [m for m in matches if m["links"]["cutoff"] >= at]
    refs = sorted({ref for match in matches for ref in _filings(project, match["links"])})
    return dict(run, snapshot_id=trade["snapshot_id"], filed_references=refs)
