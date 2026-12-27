"""Immutable source records, v2 market snapshots and their run/revision receipts."""

import json
import re
import time
from collections.abc import Callable
from decimal import Decimal
from operator import itemgetter
from pathlib import Path
from tempfile import TemporaryDirectory

from src.nautilus_daily.contract import digest, require
from src.projects.ids import check_id
from .index import Index
from . import catalog, disclosures


def _revision(identity: dict, prior: dict | None, reason: str | None, changes: dict | None) -> dict:
    if not prior:
        return {}
    require(
        isinstance(reason, str)
        and 0 < len(reason) <= 200
        and not disclosures.find_sensitive(reason)
        and not re.search(r"[/\\]", reason),
        "Invalid or private correction reason",
    )
    previous = prior["identity"]
    if identity | {"revision": previous["revision"]} == previous:
        return previous["revision"]
    return dict(previous=prior["id"], reason=reason, changes=changes)


class EvidenceStore(Index):
    """Operator publication API. Vibe only uses the read methods."""

    def _publish(
        self,
        project: str,
        kind: str,
        instrument: dict,
        series: dict,
        rows: list,
        *,
        links: dict | None = None,
        prior: dict | None = None,
        reason: str | None = None,
        changes: dict | None = None,
        collected_at: list[int] | None = None,
    ) -> str:
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        content = [disclosures.content(r) for r in rows] if kind in disclosures.KINDS else rows
        identity = dict(kind=kind, instrument=instrument, series=series, checksum=digest({"rows": content}))
        identity["revision"] = _revision(identity, prior, reason, changes)
        if links:
            identity["links"] = digest(links)
        key = digest(identity)
        if not links:
            check_id(project, "prj")
            log = self.root / "attempts" / project
            log.mkdir(parents=True, exist_ok=True)
            with (log / f"{key}.jsonl").open("a", encoding="utf-8") as attempts:
                attempts.write(
                    json.dumps(dict(attempted_at=time.time_ns() // 1_000_000, collected_at=collected_at or [])) + "\n"
                )
        with TemporaryDirectory(dir=self.root) as temp:
            directory = Path(temp)
            if kind == "catalog":
                metadata = catalog.publish(directory, instrument, series, rows)
            else:
                (directory / "records.json").write_text(json.dumps(rows, allow_nan=False))
                metadata = {"records_checksum": digest({"rows": rows})}
            manifest = dict(
                format=1,
                metadata=metadata,
                id=key,
                kind=kind,
                identity=identity,
                links=links or {},
                published_at=time.time_ns() // 1_000_000,
            )
            return self.commit(project, directory, manifest)

    def _source_rows(self, project: str, data: dict) -> list[dict]:
        if data["kind"] != "catalog":
            return self.records(data)
        scope = data["identity"]["series"]
        return self.read_market(project, data["id"], scope["start"], scope["end"], 2**63 - 1)["bars"]

    def _missing_history(
        self, project: str, prior: dict, old: list[dict], incoming: list[dict], key: Callable
    ) -> list[dict]:
        """A gap between two editions must not reset the last proven availability."""
        missing = set(map(key, incoming)) - set(map(key, old))
        restored = []
        while missing and (previous := prior["identity"]["revision"].get("previous")):
            prior = self.get(project, previous)
            found = [row for row in self._source_rows(project, prior) if key(row) in missing]
            restored.extend(found)
            missing.difference_update(map(key, found))
        return restored

    def publish_events(
        self,
        project: str,
        instrument: dict,
        series: dict,
        kind: str,
        rows: list[dict],
        *,
        previous: str | None = None,
        reason: str | None = None,
    ) -> str:
        prior = self.get(project, previous) if previous else None
        incoming = disclosures.validate(kind, series, rows)
        old: list[dict] = []
        history: list[dict] = []
        if prior:
            require(
                prior["kind"] == kind
                and prior["identity"]["instrument"] == instrument
                and prior["identity"]["series"]["source"] == series["source"]
                and reason,
                "Incompatible disclosure revision",
            )
            old = self.records(prior)
            history = self._missing_history(project, prior, old, incoming, lambda r: disclosures.event_key(kind, r))
        editions = disclosures.prepare(kind, incoming, old + history)
        collected = sorted({r["collected_at"] for r in rows if "collected_at" in r})
        changes = disclosures.changes(kind, series, old, editions) if prior else None
        return self._publish(
            project,
            kind,
            instrument,
            series,
            editions,
            prior=prior,
            reason=reason,
            changes=changes,
            collected_at=collected,
        )

    def read_events(self, project: str, key: str, cutoff: int) -> dict:
        data = self.get(project, key)
        require(data["kind"] in disclosures.KINDS, "Invalid disclosure snapshot")
        result = disclosures.visible(data, self.records(data), cutoff)
        if result.get("previous") and not self.find(project, key=result["previous"]):
            result.pop("previous")
        return result

    def register_experiment(self, project: str, links: dict, result: dict) -> str:
        """Publish a verified offline experiment separately from daily simulation receipts."""
        require(links["version"] == 1 and set(result) == {"strategy", "paths", "comparisons"}, "Invalid experiment")
        for key, path in result["paths"].items():
            require(
                path["path_id"] == key and all(path[k] == links[k] for k in ("run_id", "freeze_id")),
                "Conflicting experiment path",
            )
        return self._publish(project, "experiment", {}, {}, [result], links=links)

    def register_run(self, project: str, summary: dict, run: dict) -> str:
        """Bind an exact v1 summary to the verified handoff, independently of Vibe note ids."""
        from .receipts import validate_run

        links = validate_run(self, project, summary, run)
        return self._publish(project, "run", {}, {}, [run], links=links)

    def research_ranges(self, data: dict, cutoff: int) -> list[dict]:
        """Actual intervals supported by sealed observations at the filing's decision time."""
        scope = data["identity"]["series"]
        if data["kind"] != "catalog":
            return _event_ranges(disclosures.visible(data, self.records(data), cutoff), cutoff)
        if scope.get("coverage") in ("unavailable", "unknown"):
            return []
        raw = catalog.verify_files(self.root / "objects" / data["id"], data["metadata"])
        ranges: list[dict] = []
        for bar in json.loads(raw):
            if bar["available_at"] > cutoff:
                continue
            if ranges and ranges[-1]["end"] == bar["time"]:
                ranges[-1]["end"] = bar["close_time"]
            else:
                ranges.append(dict(start=bar["time"], end=bar["close_time"]))
        return ranges

    def register_research(self, project: str, filed_reference: str, market: str, events: list[str], cutoff: int) -> str:
        """Pin the evidence used by a verified independent research revision."""
        from src.projects.shared import get_store

        note, _ = get_store().filed_revision(filed_reference)
        require(
            note.project_id == project and not note.is_nautilus_review and type(cutoff) is int,
            "Invalid research filing",
        )
        primary = self.get(project, market)
        require(primary["kind"] == "catalog", "Missing market snapshot")
        sources = [primary]
        for key in sorted(set(events)):
            data = self.get(project, key)
            require(
                data["kind"] in disclosures.KINDS
                and data["identity"]["instrument"] == primary["identity"]["instrument"],
                "Wrong research instrument",
            )
            sources.append(data)
        inputs = [
            dict(snapshot_id=data["id"], purpose="research", ranges=self.research_ranges(data, cutoff))
            for data in sources
        ]
        links = dict(filed_reference=filed_reference, cutoff=cutoff, inputs=inputs)
        return self._publish(project, "research", {}, {}, [links], links=links)

    def publish_market(
        self,
        project: str,
        instrument: dict,
        series: dict,
        rows: list[dict],
        *,
        previous: str | None = None,
        reason: str | None = None,
    ) -> str:
        """Publish an immutable Catalog version. Never replace a prior object."""
        indexed = catalog.index_rows(rows)
        rows = sorted(rows, key=lambda row: row["time"])
        prior = self.get(project, previous) if previous else None
        changes = None
        if prior:
            before = prior["identity"]
            require(
                before["kind"] == "catalog"
                and before["instrument"]["id"] == instrument["id"]
                and before["instrument"]["product"] == instrument["product"]
                and reason
                and len(reason) <= 200,
                "Invalid correction",
            )
            scope = before["series"]
            require(
                all(series[k] == scope[k] for k in ("interval", "price_type", "adjustment")), "Incompatible correction"
            )
            old = self._source_rows(project, prior)
            for bar in self._missing_history(project, prior, old, rows, itemgetter("time")):
                _bar_changes(bar, indexed[bar["time"]])
            changes = _changes(old, indexed, series)
        return self._publish(project, "catalog", instrument, series, rows, prior=prior, reason=reason, changes=changes)

    def read_market(self, project: str, key: str, start: int, end: int, cutoff: int) -> dict:
        """Read only the selected object, with exclusive end and a fixed decision instant."""
        data = self.get(project, key)
        require(data["kind"] == "catalog" and start < end, "Invalid market query")
        identity = data["identity"]
        inst, series = identity["instrument"], identity["series"]
        result = catalog.read(self.root / "objects" / key, inst, series, data["metadata"], start, end, cutoff)
        for a, b in ((start, min(end, series["start"])), (max(start, series["end"]), end)):
            if a < b:
                result["gaps"].append(dict(start=a, end=b, reason="outside_snapshot"))
        return dict(
            result,
            snapshot_id=key,
            instrument=inst,
            series=series,
            cutoff=cutoff,
            start=start,
            end=end,
            **identity["revision"],
        )

    def publish_aux(self, project: str, instrument: dict, series: dict, kind: str, rows: list) -> str:
        """Seal public quotes or funding without order, account or ledger fields."""
        require(kind in ("funding", "book"), "Unknown input type")
        fields = ("rate",) if kind == "funding" else ("bid", "ask")
        previous = series["start"] - 1
        for row in rows:
            require(
                set(row) == {"time", "available_at", *fields}
                and type(row["time"]) is type(row["available_at"]) is int
                and previous < row["time"] < series["end"]
                and row["time"] <= row["available_at"]
                and all(isinstance(row[k], str) and re.fullmatch(r"-?\d+(?:\.\d+)?", row[k]) for k in fields),
                "Invalid auxiliary input",
            )
            if kind == "book":
                require(0 < Decimal(row["bid"]) < Decimal(row["ask"]), "Invalid quote")
            previous = row["time"]
        return self._publish(project, kind, instrument, series, rows)


def _value_changes(before: dict, after: dict) -> list[str]:
    return [
        k
        for k in ("open", "high", "low", "close", "raw_volume")
        if before[k] is not None and Decimal(before[k]) != Decimal(after[k])
    ]


def _bar_changes(before: dict | None, after: dict | None) -> list[str]:
    if not after or after.get("confirmed") is not True:
        return ["coverage"]
    times = [after[k] for k in ("published_at", "available_at") if k in after]
    require(all(type(t) is int for t in times), "Unknown correction availability")
    if not before:
        require(times, "Missing backfill availability")
        return ["coverage"]
    if before["raw_volume"] is not None and after.get("raw_volume") is None:
        return ["coverage"]
    changed = _value_changes(before, after)
    known = max([before["close_time"], *times])
    prior = before["available_at"]
    require(known > prior if changed else known >= prior, "Invalid correction availability")
    if known != prior:
        changed.append("available_at")
    return changed


def _changes(old: list[dict], after: dict[int, dict], series: dict) -> dict:
    before = {r["time"]: r for r in old}
    changes = {}
    for t in before.keys() | after.keys():
        changed = _bar_changes(before.get(t), after.get(t))
        if changed:
            changes[t] = changed
    if not changes:
        return dict(start=series["start"], end=series["end"], fields=["rules"])
    period = catalog.PERIOD_MS[series["interval"]]
    last = max(changes)
    end = before[last]["close_time"] if last in before else min(last + period, series["end"])
    return dict(start=min(changes), end=end, fields=sorted(set().union(*changes.values())))


def _event_ranges(view: dict, cutoff: int) -> list[dict]:
    start = view.get("actual_start", view["start"])
    # Event timestamps are inclusive at the cutoff. Indexed ranges are half-open.
    end = min(view.get("actual_end", view["end"]), cutoff + 1)
    if view["coverage"] == "complete" or (view["coverage"] == "partial" and "actual_start" in view):
        return [dict(start=start, end=end)] if start < end else []
    instants = {r["available_at"] for r in view["records"] if start <= r["available_at"] < end}
    return [dict(start=t, end=t + 1) for t in sorted(instants)]
