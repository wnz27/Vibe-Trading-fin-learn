"""Private P2 catalog. Only window headers are exposed before an owner decision."""

from src.evidence.store import EvidenceStore
from src.experiments import inputs, planning
from src.nautilus_daily.contract import digest, parse_record, require
from src.nautilus_daily.okx import DAY
from .registry import Registry, WARMUP, library, overlaps

BASES = ("BTC", "ETH")


def _choice(record: dict) -> dict:
    links = record["links"]
    return dict(id=record["id"], start=links["start"], end=links["end"], fingerprint=digest(links))


class Vault:
    """Separate filesystem and PostgreSQL namespace, sharing the library's usage history."""

    def __init__(self, public: EvidenceStore, project: str):
        self.public = public
        self.project = project
        self.store = EvidenceStore(public.root / "sealed", public.dsn)
        self.registry = Registry(library())

    def seal(self, snapshots: list[str], *, origin: str) -> dict:
        """Operator import only. Bind exact auxiliary editions at intake, never at approval."""
        markets = inputs.select(self.store, self.project, planning.inventory(self.store, self.project), snapshots)
        require(
            origin.strip()
            and [m["rules"]["base"] for m in markets] == list(BASES)
            and all(not m["gaps"] for m in markets)
            and len({(m["start"], m["end"]) for m in markets}) == 1,
            "封存来源不明或缺少同窗五类输入",
        )
        start, end = markets[0]["start"], markets[0]["end"]
        require(not start % DAY and not end % DAY and 0 < end - start <= 245 * DAY, "封存区间须为 UTC 整日")
        links = dict(origin=origin, start=start, end=end, markets={m["rules"]["base"]: m for m in markets})
        key = self.store._publish(self.project, "sealed", {}, {}, [], links=links)
        return _choice(self.store.get(self.project, key))

    def choices(self) -> list[dict]:
        records = self.store.find(self.project, kind="sealed")
        return sorted(map(_choice, records), key=lambda item: item["start"])

    def lineage(self, snapshot_id: str) -> set[str]:
        """Follow corrections only through manifests still granted to this project."""
        versions: set[str] = set()
        for store in (self.public, self.store):
            key = snapshot_id
            while key and key not in versions:
                records = store.find(self.project, key=key)
                if not records:
                    break
                versions.add(key)
                key = records[0]["identity"]["revision"].get("previous")
        return versions

    def markets(self, choice: dict) -> dict:
        record = self.store.get(self.project, choice["id"])
        require(record["kind"] == "sealed" and _choice(record) == choice and record["links"]["origin"], "封存凭据不符")
        return record["links"]["markets"]

    def development_end(self) -> str:
        """The current project's published trading history is already available for research."""
        from .planning import last_day

        records = self.public.find(self.project, kind="catalog")
        return last_day(
            max(
                self.registry.project_end(self.project),
                max(
                    (
                        r["identity"]["series"]["end"]
                        for r in records
                        if r["identity"]["instrument"]["id"] in {f"{b}-USDT-SWAP.OKX" for b in BASES}
                    ),
                    default=0,
                ),
            )
        )

    def _warmup(self, batch: dict, choice: dict, *, planned: bool = False) -> None:
        start = choice["start"]
        warmup = dict(start=start - WARMUP, end=start)
        self.registry.require_history(batch, warmup)
        for path in (self.store.root / "objects").glob("*/manifest.json"):
            record = parse_record(path.read_bytes())
            if record["kind"] != "sealed":
                continue
            other = _choice(record)
            if planned and any(
                w["start"] <= other["start"] and other["end"] <= w["end"] <= start for w in batch["windows"]
            ):
                continue
            if overlaps(warmup, other):
                require(
                    all(self.registry.opened(base, other) for base in batch["roster"]), "预热与尚未启用的封存区间冲突"
                )

    def _exposure(self, batch: dict) -> None:
        # Public snapshots stay exposed even after grants are withdrawn, across all projects
        # and correction chains. Inspect manifests only, never load a sealed price here.
        contracts = {f"{base}-USDT-SWAP.OKX" for base in batch["roster"]}
        for folder in (self.public.root / "objects").glob("*"):
            record = parse_record((folder / "manifest.json").read_bytes())
            identity = record["identity"]
            require(digest(identity) == folder.name, "历史使用范围无法核验")
            if identity["instrument"].get("id") not in contracts or record["kind"] not in (
                "catalog",
                "funding",
                "book",
            ):
                continue
            span = identity["series"].copy()
            if record["kind"] in ("funding", "book"):
                span["end"] -= 1
            for choice in batch["windows"]:
                require(not overlaps(choice, span), f"区间已暴露 · {choice['start']}–{choice['end']}")

    def check(self, batch: dict) -> None:
        for choice in batch["windows"]:
            markets = self.markets(choice)
            for base in batch["roster"]:
                inputs.load(self.store, self.project, markets[base], verify=False)
        self._exposure(batch)
        self.registry.check(batch)

    def reserve(self, batch: dict) -> dict:
        # The P2 writer lock covers the last exposure/grant check and the entire file claim.
        with self.public.transaction(write=True):
            if batch["stage"] == "rolling":
                require(batch["development_end"] >= self.development_end(), "已暴露区间变更，请新建修订")
            self.check(batch)
            for choice in batch["windows"]:
                self._warmup(batch, choice, planned=True)
            return self.registry.reserve(batch)

    def open_window(self, batch: dict, choice: dict) -> dict:
        with self.public.transaction(write=True):
            self._warmup(batch, choice)
            self._exposure(dict(batch, windows=[choice]))
            return self.registry.open_window(batch, choice["id"])
