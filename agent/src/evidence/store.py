"""Immutable source records, v2 market snapshots and their run/revision receipts."""

import json
import re
import time
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from src.nautilus_daily.contract import digest, require
from src.projects.ids import check_id
from .index import Index
from . import catalog, disclosures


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
        revision: dict | None = None,
    ) -> str:
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if revision:
            reason = revision["reason"]
            require(
                isinstance(reason, str)
                and 0 < len(reason) <= 200
                and not disclosures.find_sensitive(reason)
                and not re.search(r"[/\\]", reason),
                "Invalid or private correction reason",
            )
        content = rows
        if kind in disclosures.KINDS:
            content = [{k: v for k, v in r.items() if k != "collected_at"} for r in rows]
        identity = dict(
            kind=kind, instrument=instrument, series=series, checksum=digest({"rows": content}), revision=revision or {}
        )
        if links:
            identity["links"] = digest(links)
        key = digest(identity)
        if not links:
            check_id(project, "prj")
            log = self.root / "attempts" / project
            log.mkdir(parents=True, exist_ok=True)
            collected = sorted({r["collected_at"] for r in rows if type(r.get("collected_at")) is int})
            with (log / f"{key}.jsonl").open("a", encoding="utf-8") as attempts:
                attempts.write(
                    json.dumps(dict(attempted_at=time.time_ns() // 1_000_000, collected_at=collected)) + "\n"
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
        revision = {}
        rows = disclosures.prepare(kind, series, rows)
        if previous:
            prior = self.get(project, previous)
            require(
                prior["kind"] == kind
                and prior["identity"]["instrument"] == instrument
                and prior["identity"]["series"]["source"] == series["source"]
                and reason,
                "Incompatible disclosure revision",
            )
            revision = dict(
                previous=previous, reason=reason, changes=disclosures.changes(kind, series, self.records(prior), rows)
            )
        return self._publish(project, kind, instrument, series, rows, revision=revision)

    def read_events(self, project: str, key: str, cutoff: int) -> dict:
        data = self.get(project, key)
        require(data["kind"] in disclosures.KINDS, "Invalid disclosure snapshot")
        result = disclosures.visible(data, self.records(data), cutoff)
        if result.get("previous") and not self.find(project, key=result["previous"]):
            result.pop("previous")
        return result

    def register_run(self, project: str, summary: dict, run: dict) -> str:
        """Bind an exact v1 summary to the verified handoff, independently of Vibe note ids."""
        from .receipts import validate_run

        links = validate_run(self, project, summary, run)
        return self._publish(project, "run", {}, {}, [run], links=links)

    def research_ranges(self, data: dict, cutoff: int) -> list[dict]:
        """Actual intervals supported by sealed observations at the filing's decision time."""
        scope = data["identity"]["series"]
        if scope.get("coverage") in ("unavailable", "unknown"):
            return []
        if data["kind"] != "catalog":
            return _event_ranges(scope, cutoff)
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
                data["kind"] in disclosures.KINDS and data["identity"]["instrument"] == primary["identity"]["instrument"],
                "Wrong research instrument",
            )
            self.records(data)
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
        revision = {}
        if previous:
            before = self.get(project, previous)["identity"]
            require(
                before["kind"] == "catalog"
                and before["instrument"]["id"] == instrument["id"]
                and before["instrument"]["product"] == instrument["product"]
                and reason
                and len(reason) <= 200,
                "Invalid correction",
            )
            prior = before["series"]
            require(
                all(series[k] == prior[k] for k in ("interval", "price_type", "adjustment")), "Incompatible correction"
            )
            old = self.read_market(project, previous, prior["start"], prior["end"], 2**63 - 1)
            revision = dict(previous=previous, reason=reason, changes=_changes(old["bars"], rows, series))
        return self._publish(project, "catalog", instrument, series, rows, revision=revision)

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


def _changes(old: list[dict], rows: list[dict], series: dict) -> dict:
    before = {r["time"]: r for r in old}
    after = {r["time"]: r for r in rows}
    changes = {}
    for t in before.keys() | after.keys():
        if t not in before or t not in after:
            if t in after and after[t].get("confirmed"):
                require("published_at" in after[t] or "available_at" in after[t], "Missing backfill availability")
            changes[t] = ["coverage"]
            continue
        changed = [
            k
            for k in ("open", "high", "low", "close", "raw_volume")
            if after[t].get(k) is not None and Decimal(before[t][k]) != Decimal(after[t][k])
        ]
        close = before[t]["close_time"]
        known = max(after[t].get("published_at", close), after[t].get("available_at", close))
        if changed or before[t]["available_at"] > close:
            require("published_at" in after[t] or "available_at" in after[t], "Missing correction availability")
            require(known >= before[t]["available_at"], "Correction predates prior availability")
        if not after[t].get("confirmed") or before[t]["raw_volume"] is not None and after[t].get("raw_volume") is None:
            changed.append("coverage")
        if known != before[t]["available_at"]:
            changed.append("available_at")
        if changed:
            changes[t] = changed
    if not changes:
        return dict(start=series["start"], end=series["end"], fields=["rules"])
    period = catalog.PERIOD_MS[series["interval"]]
    last = max(changes)
    end = before[last]["close_time"] if last in before else min(last + period, series["end"])
    return dict(start=min(changes), end=end, fields=sorted(set().union(*changes.values())))


def _event_ranges(scope: dict, cutoff: int) -> list[dict]:
    if scope["coverage"] == "partial" and "actual_start" not in scope:
        return []
    start = scope.get("actual_start", scope["start"])
    end = min(scope.get("actual_end", scope["end"]), cutoff)
    return [dict(start=start, end=end)] if start < end else []
