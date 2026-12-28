"""Resolve exact, project-granted P2 versions once, before requesting approval."""

from decimal import Decimal, InvalidOperation

from src.evidence import catalog
from src.evidence.query import filing_receipt
from src.evidence.store import EvidenceStore
from src.nautilus_daily.contract import Invalid, require
from src.nautilus_daily.okx import DAY, HOUR, check_swap
from src.projects.shared import get_store


def source_view(store: EvidenceStore, project: str, source: dict) -> dict:
    """Resolve the origin on the server, retaining a different P2 selection separately."""
    if ref := source.get("filed_reference"):
        note, _ = get_store().filed_revision(ref)
        if note.project_id != project:
            raise KeyError
        receipt = filing_receipt(store, note)
        require("links" in receipt, "原复盘未关联唯一快照")
        links = receipt["links"]
        origin = next(i for i in links["inputs"] if i["purpose"] in ("trade", "research"))
        source["origin"] = origin["snapshot_id"]
        source.setdefault("cutoff", links["cutoff"])
        source.setdefault("snapshot_id", source["origin"])
    if key := source.get("snapshot_id"):
        identity = store.get(project, key)["identity"]
        series = identity["series"]
        require(
            identity["kind"] == "catalog" and series["interval"] == "1m" and series["price_type"] == "trade",
            "请选择成交分钟线",
        )
        source.update(instrument=identity["instrument"]["id"], venue=identity["instrument"]["venue"])
        source.setdefault("start", series["start"])
        source.setdefault("end", series["end"])
        source.setdefault("cutoff", source["end"])
        require(source["start"] < source["end"], "无效的证据区间")
    return source


def _purpose(record: dict, start: int, end: int) -> str | None:
    series, kind = record["identity"]["series"], record["kind"]
    if series.get("source") != "OKX":
        return None
    if kind in ("funding", "book"):
        return kind if (series["start"], series["end"]) == (start, end + 1) else None
    if kind != "catalog" or series["adjustment"] != "na":
        return None
    key = (series["interval"], series["price_type"], series["start"], series["end"])
    if key == ("1h", "trade", start - 90 * DAY, start):
        return "warmup"
    if key == ("1m", "mark", start, end):
        return "mark"
    return None


def _entry(data: dict, purpose: str) -> dict:
    identity = data["identity"]
    series = identity["series"]
    checksum = data["metadata"]["checksum"] if data["kind"] == "catalog" else identity["checksum"]
    return dict(purpose=purpose, snapshot_id=data["id"], checksum=checksum, start=series["start"], end=series["end"])


def _quality(store: EvidenceStore, data: dict, item: dict) -> list[str]:
    name, start, end = item["purpose"], item["start"], item["end"]
    if data["kind"] == "catalog":
        meta = data["metadata"]
        catalog.verify_files(store.root / "objects" / data["id"], meta)
        return [f"{name} {g['start']}–{g['end']} · {g['reason']}" for g in meta["gaps"]]
    rows = store.records(data)
    if name == "funding":
        actual = {r["time"] for r in rows}
        return [f"funding · 缺少结算 {t}" for t in range(start, end, 8 * HOUR) if t not in actual]
    return [] if rows else [f"book · {start}–{end} 无历史盘口"]


def _contract_gaps(inst: dict, start: int, end: int) -> list[str]:
    try:
        check_swap(inst)
        limits = [Decimal(inst[k]) for k in ("price_step", "size_step", "min_size", "max_size", "multiplier")]
        require(
            inst["version"]
            and all(value.is_finite() and value > 0 for value in limits)
            and Decimal(inst["min_size"]) <= Decimal(inst["max_size"])
            and inst.get("valid_from", 0) <= start < end <= inst.get("valid_until", end),
            "合约规则无效",
        )
    except (KeyError, TypeError, InvalidOperation, Invalid):
        return [f"合约规则缺失或无效 · {start}–{end}"]
    return []


def _market(store: EvidenceStore, trade: dict, records: list[dict]) -> dict:
    inst, series = trade["identity"]["instrument"], trade["identity"]["series"]
    start, end = series["start"], series["end"]
    gaps = _contract_gaps(inst, start, end)
    matches = {"trade": trade}
    for record in sorted(records, key=lambda r: r["published_at"]):
        if record["identity"]["instrument"] == inst and (name := _purpose(record, start, end)):
            matches[name] = record
    inputs = []
    for purpose in ("trade", "mark", "warmup", "book", "funding"):
        if purpose not in matches:
            a, b = (start - 90 * DAY, start) if purpose == "warmup" else (start, end)
            gaps.append(f"{purpose} · {a}–{b} 缺少同版输入")
            continue
        data = matches[purpose]
        item = _entry(data, purpose)
        inputs.append(item)
        try:
            gaps.extend(_quality(store, data, item))
        except (ValueError, OSError):
            gaps.append(f"{purpose} · {item['snapshot_id']} 校验失败")
    return dict(instrument=inst["id"], rules=inst, inputs=inputs, gaps=gaps, start=start, end=end)


def select(store: EvidenceStore, project: str, choices: list[dict], snapshots: list[str] | None) -> list[dict]:
    """Pair each chosen trade snapshot with its own contract and four auxiliary series."""
    if snapshots is None:
        latest: dict[str, str] = {}
        for c in choices:
            latest.setdefault(c["instrument"], c["snapshot_id"])
        snapshots = list(latest.values())
    if not snapshots:
        return []
    require(set(snapshots) <= {c["snapshot_id"] for c in choices}, "非本项目 OKX 成交快照")
    records = [r for kind in ("catalog", "book", "funding") for r in store.find(project, kind=kind)]
    selected = [_market(store, store.get(project, key), records) for key in snapshots]
    require(len({m["instrument"] for m in selected}) == len(selected), "同一合约只能选一个版本")
    return sorted(selected, key=lambda m: m["instrument"])


def load(store: EvidenceStore, project: str, market: dict, *, verify: bool) -> dict:
    """Re-open by exact id, even if a newer publication now exists."""
    result = {}
    for entry in market["inputs"]:
        purpose, key = entry["purpose"], entry["snapshot_id"]
        try:
            data = store.get(project, key)
            require(_entry(data, purpose) == entry and data["identity"]["instrument"] == market["rules"], "版本不匹配")
            if verify:
                require(not _quality(store, data, entry), "数据缺口")
        except (ValueError, OSError, KeyError):
            raise Invalid(f"{market['instrument']} A/B · {purpose} · {key} 缺失、损坏或已撤权") from None
        result[purpose] = data
    return result
