"""Durable, cross-project claims in the independent executor's research library."""

import os
from pathlib import Path

from src.nautilus_daily.contract import digest, identifier, parse_record, require
from src.nautilus_daily.okx import DAY
from src.projects.files import locked, write_atomic
from src.projects.store import canonical_json, now_iso

DEFAULT_LIBRARY = Path.home() / "local_data" / "zk_n_data"
WARMUP = 90 * DAY


def library() -> Path:
    root = os.getenv("NAUTILUS_PATH")
    return (Path(root) if root else DEFAULT_LIBRARY).resolve() / "runs" / "perp"


def overlaps(a: dict, b: dict) -> bool:
    return a["start"] < b["end"] and b["start"] < a["end"]


class Registry:
    """A single fsynced replacement commits every contract, including unstarted paths."""

    def __init__(self, root: Path):
        self.root = root
        self.file = root / "validations.json"
        self.lock = root / ".validations.lock"

    def _read(self) -> dict:
        if not self.file.exists():
            require(not (self.root / ".initialized").exists(), "登记历史缺失，无法核验")
            return {}
        data = parse_record(self.file.read_bytes())
        require(digest(data["entries"]) == data["seal"], "登记历史无法核验")
        return data["entries"]

    def _write(self, entries: dict) -> None:
        write_atomic(self.file, canonical_json(dict(entries=entries, seal=digest(entries))))

        if not (self.root / ".initialized").exists():
            write_atomic(self.root / ".initialized", "1")

    def lookup(self, run_id: str) -> dict | None:
        return self._read().get(run_id)

    def project_end(self, project: str) -> int:
        """Include spent days across every validation id, even after publication failure."""
        return max(
            (w["end"] for e in self._read().values() if e["project_id"] == project for w in e["windows"]), default=0
        )

    def require_history(self, batch: dict, warmup: dict) -> None:
        """Never spend a new batch while its warmup is still restricted."""
        for prior in self._read().values():
            if set(prior["roster"]).isdisjoint(batch["roster"]):
                continue
            for reserved in prior["windows"][len(prior["access"]) :]:
                require(not overlaps(warmup, reserved), "预热需等待较早的计分窗按原用途启用")

    def opened(self, base: str, choice: dict) -> bool:
        """Warmup cannot disclose any score day that remains sealed for this instrument."""
        for entry in self._read().values():
            if base not in entry["roster"]:
                continue
            for active in entry["windows"][: len(entry["access"])]:
                if active["start"] <= choice["start"] and active["end"] >= choice["end"]:
                    return True
        return False

    def _legacy(self):
        for marker in self.root.rglob("oos-*.lock"):
            key = identifier(marker.read_text().strip())
            proof = marker.parent / key / "run.json"
            require(proof.is_file(), "旧版独占登记缺少运行凭据，无法核验使用范围")
            record = parse_record(proof.read_bytes())
            start, split, end = (record.get(k) for k in ("start", "split", "end"))
            require(
                record.get("run_id") == key
                and all(type(t) is int and t % (DAY * 1_000_000) == 0 for t in (start, split, end))
                and start < split < end
                and marker.name == f"oos-{start}.lock",
                "旧版登记区间无法核验",
            )
            # The legacy engine also observed the entire development prefix.
            yield dict(start=start // 1_000_000, end=end // 1_000_000)

    def _check(self, batch: dict, entries: dict) -> None:
        legacy = list(self._legacy())
        for window in batch["windows"]:
            require(not any(overlaps(window, old) for old in legacy), "旧版研究区间冲突")
            for prior in entries.values():
                if set(batch["roster"]).isdisjoint(prior["roster"]):
                    continue
                for used in prior["windows"]:
                    start = used["start"]
                    if any(a["window"] == used["id"] for a in prior["access"]):
                        start -= WARMUP
                    require(not overlaps(window, dict(used, start=start)), "计分日与既往使用区间冲突")

    def check(self, batch: dict) -> None:
        self._check(batch, self._read())

    def reserve(self, batch: dict) -> dict:
        with locked(self.lock):
            entries = self._read()
            require(batch["run_id"] not in entries, "运行已登记")
            self._check(batch, entries)
            entry: dict = dict(batch, registered_at=now_iso(), access=[])
            entries[batch["run_id"]] = entry
            self._write(entries)
            return entry

    def open_window(self, batch: dict, window_id: str) -> dict:
        """Record the one authorized load before any history or score file is read."""
        with locked(self.lock):
            entries = self._read()
            entry = entries[batch["run_id"]]
            require(all(entry[k] == v for k, v in batch.items()), "登记名单或版本已变更")
            index = len(entry["access"])
            require(index < len(entry["windows"]) and entry["windows"][index]["id"] == window_id, "未授权或重复启用")
            end = entry["windows"][index]["start"]
            warmup = dict(start=end - WARMUP, end=end)
            self.require_history(entry, warmup)
            access = dict(window=window_id, opened_at=now_iso(), warmup=warmup)
            entry["access"].append(access)
            self._write(entries)
            return access
