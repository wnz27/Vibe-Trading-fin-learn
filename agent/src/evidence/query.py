"""Read-only evidence navigation from a verified project revision."""

from src.nautilus_daily.contract import digest, fingerprint, require
from src.projects.shared import get_store
from src.projects.models import NoteRevision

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


def _intervals(store: EvidenceStore, data: dict, links: dict, entry: dict) -> list[dict]:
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
    result = []
    for receipt in store.find(project, link={"inputs": [{"snapshot_id": key}]}):
        links = receipt["links"]
        entry = next(i for i in links["inputs"] if i["snapshot_id"] == key)
        spans = [s for s in _intervals(store, data, links, entry) if s["start"] < end and start < s["end"]]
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


def _run(store: EvidenceStore, project: str, receipt: dict, view: dict) -> dict:
    (run,) = store.records(receipt)
    links = receipt["links"]
    start, end, cutoff = view["start"], view["end"], view["cutoff"]
    run["observations"] = {}
    received = run.pop("engine_bars")
    for item in links["inputs"]:
        data = store.get(project, item["snapshot_id"])
        if item["purpose"] in ("book", "funding"):
            run["observations"][item["purpose"]] = [
                r for r in store.records(data) if start <= r["time"] < end and r["available_at"] <= cutoff
            ]
        if item["purpose"] == "trade" and item["snapshot_id"] == view["snapshot_id"]:
            original = [r for r in received if start <= r["time"] < end and r["close_time"] <= cutoff]
            if len(original) != len(view["engine"]) or any(
                not row.items() <= delivered.items() for row, delivered in zip(original, view["engine"])
            ):
                view["engine_error"] = "v2 replay differs from the original input receipt"
                view["original_engine"] = original
    run["fills"] = [f for f in run["fills"] if start < f["time"] <= min(end, cutoff)]
    run["positions"] = [p for p in run["positions"] if start <= p["time"] <= min(end, cutoff)]
    return dict(run, **{k: links[k] for k in ("series_id", "study_date", "revision")})


def review(
    store: EvidenceStore,
    note: NoteRevision,
    snapshot_id: str | None = None,
    start: int | None = None,
    end: int | None = None,
    cutoff: int | None = None,
) -> dict:
    """Pin by original summary digest or an explicit independent research citation."""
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
    links = receipt["links"]
    origin = (
        links["inputs"][0]["snapshot_id"]
        if receipt["kind"] == "research"
        else next(i["snapshot_id"] for i in links["inputs"] if i["purpose"] == "trade")
    )
    frozen = {i["snapshot_id"] for i in links["inputs"]} if receipt["kind"] == "run" else set()
    choices = {m["id"]: _choice(m, frozen) for m in store.find(project, kind="catalog")}
    key = snapshot_id or origin
    require(origin in choices and key in choices, "Missing snapshot or permission")
    source, target = choices[origin]["series"], choices[key]["series"]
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
    incompatible = [k for k in ("interval", "price_type", "adjustment") if target[k] != source[k]]
    if incompatible and key not in frozen:
        return dict(
            view,
            bars=[],
            engine=[],
            gaps=[dict(start=start, end=end, reason="incompatible: " + ", ".join(incompatible))],
        )
    result = store.read_market(project, key, start, end, cutoff)
    view.update(result, series=target)
    if key in frozen:
        view["run"] = _run(store, project, receipt, view)
    elif key != origin:
        matches = store.find(project, kind="run", link={"inputs": [{"snapshot_id": key, "purpose": "trade"}]})
        if len(matches) == 1:
            view["run"] = _run(store, project, matches[0], view)
    if key == origin:
        studies = [receipt] if receipt["kind"] == "research" else []
    else:
        studies = store.find(project, kind="research", link={"inputs": [{"snapshot_id": key}]})
    for study in studies:
        for item in study["links"]["inputs"][1:]:
            event = store.read_events(project, item["snapshot_id"], cutoff)
            if event["end"] <= start or event["start"] >= end:
                continue
            view["events"].append(dict(event, purpose=item["purpose"]))
    view["references"] = references(store, project, key, start, end)
    if previous := view.get("previous"):
        changes = view["changes"]
        if previous not in choices:
            view.pop("previous")
        else:
            a, b = max(changes["start"], start), min(changes["end"], end)
            if a < b:
                view["references"].extend(references(store, project, previous, a, b))
    return view


def run_details(
    store: EvidenceStore, project: str, run_id: str, path_id: str, freeze_id: str, sequence: int | None = None
) -> dict:
    """Locate a simulation event and its received candle by immutable upstream identifiers."""
    matches = store.find(project, kind="run", link=dict(run_id=run_id, path_id=path_id, freeze_id=freeze_id))
    require(len(matches) == 1, "Missing or ambiguous simulation receipt")
    (receipt,) = matches
    (run,) = store.records(receipt)
    for item in run["inputs"]:
        store.get(project, item["snapshot_id"])
    trade = next(item for item in run["inputs"] if item["purpose"] == "trade")
    bars = run.pop("engine_bars")
    if sequence is not None:
        run["fills"] = [f for f in run["fills"] if f["sequence"] == sequence]
        require(len(run["fills"]) == 1, "Missing fill")
        at = run["fills"][0]["time"]
        run["bar"] = next(b for b in bars if b["time"] < at <= b["close_time"])
    return dict(run, snapshot_id=trade["snapshot_id"], filed_references=_filings(project, receipt["links"]))
