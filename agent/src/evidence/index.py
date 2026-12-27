"""Rebuildable PostgreSQL projection over immutable, project-scoped publications."""

import json
import re
from contextlib import contextmanager
from pathlib import Path
from typing import Generator, Any

from src.nautilus_daily.contract import digest, require, parse_record
from src.projects.ids import check_id

from . import catalog

# Publication, revocation and rebuild must serialize, including the first table creation.
PUBLICATION_LOCK = 71381237


class Unavailable(Exception):
    """The index cannot answer. Never interpret this as an empty result."""


class Index:
    """Separate deployments by archive root, and visibility by current project grant."""

    def __init__(self, root: Path, dsn: str) -> None:
        self.root, self.dsn = root.resolve(), dsn
        self.namespace = digest({"root": str(self.root)})

    @contextmanager
    def transaction(self, *, write: bool = False) -> Generator[Any, None, None]:
        """Serialize publication with rebuild. Never create tables on a read."""
        if not self.dsn:
            raise Unavailable("Evidence index not configured")
        try:
            import psycopg
        except ImportError:
            raise Unavailable("Missing PostgreSQL driver") from None
        try:
            with psycopg.connect(self.dsn, connect_timeout=3) as db:
                if write:
                    db.execute("SELECT pg_advisory_xact_lock(%s)", (PUBLICATION_LOCK,))
                    db.execute("""CREATE TABLE IF NOT EXISTS vibe_evidence (
                        archive text, project text, id text, kind text NOT NULL,
                        seal text NOT NULL, links jsonb NOT NULL,
                        PRIMARY KEY(archive,project,id))""")
                    db.execute("CREATE INDEX IF NOT EXISTS vibe_evidence_links ON vibe_evidence USING gin (links)")
                else:
                    db.execute("SET TRANSACTION READ ONLY")
                yield db
        except psycopg.Error:
            raise Unavailable("PostgreSQL evidence index unavailable") from None

    def _grant(self, project: str, key: str) -> Path:
        check_id(project, "prj")
        require(re.fullmatch("[0-9a-f]{64}", key), "Invalid snapshot id")
        return self.root / "published" / project / key

    def manifest(self, project: str, key: str, seal: str) -> dict:
        """Validate the disk receipt and the indexed seal against the requested version."""
        grant = self._grant(project, key)
        require(
            grant.is_file() and grant.resolve() == grant and grant.read_text() == seal,
            "Missing publication permission or damaged receipt",
        )
        manifest = self.root / "objects" / key / "manifest.json"
        require(manifest.is_file() and manifest.resolve() == manifest, "Missing published manifest")
        data = parse_record(manifest.read_bytes())
        require(data.get("format") == 1, "Unknown snapshot format")
        require(
            digest(data) == seal and data["id"] == key and digest(data["identity"]) == key, "Manifest checksum mismatch"
        )
        if data["links"]:
            require(digest(data["links"]) == data["identity"]["links"], "Receipt identity mismatch")
        return data

    def find(
        self, project: str, *, kind: str | None = None, link: dict | None = None, key: str | None = None
    ) -> list[dict]:
        """Filter by project before reading any publication from disk."""
        with self.transaction() as db:
            rows = db.execute(
                """SELECT id,seal,kind,links FROM vibe_evidence WHERE archive=%s AND project=%s
                AND kind=coalesce(%s,kind) AND id=coalesce(%s,id) AND links @> %s::jsonb ORDER BY id""",
                (self.namespace, project, kind, key, json.dumps(link or {})),
            )
            results = []
            for sid, seal, indexed_kind, indexed_links in rows:
                manifest = self.manifest(project, sid, seal)
                require(
                    manifest["kind"] == indexed_kind and manifest["links"] == indexed_links,
                    "Index and publication disagree",
                )
                results.append(manifest)
            return results

    def get(self, project: str, key: str) -> dict:
        """Resolve one exact project-scoped version or fail closed."""
        matches = self.find(project, key=key)
        require(len(matches) == 1, "Missing snapshot or permission")
        return matches[0]

    def records(self, data: dict) -> list:
        """Check the private payload separately from the discovery index."""
        path = self.root / "objects" / data["id"] / "records.json"
        require(path.is_file() and not path.is_symlink(), "Missing receipt payload")
        rows = json.loads(path.read_bytes())
        require(digest({"rows": rows}) == data["metadata"]["records_checksum"], "Record checksum mismatch")
        return rows

    def _verify(self, data: dict) -> None:
        if data["kind"] == "catalog":
            catalog.verify_files(self.root / "objects" / data["id"], data["metadata"])
        else:
            self.records(data)

    def _insert(self, db: Any, project: str, data: dict) -> None:
        seal = digest(data)
        row = db.execute(
            """INSERT INTO vibe_evidence VALUES (%s,%s,%s,%s,%s,%s::jsonb)
            ON CONFLICT (archive,project,id) DO UPDATE SET seal=vibe_evidence.seal RETURNING seal""",
            (self.namespace, project, data["id"], data["kind"], seal, json.dumps(data["links"])),
        ).fetchone()
        require(row[0] == seal, "Conflicting snapshot seal")

    def _bound_research(self, project: str, links: dict) -> dict | None:
        # A grant can survive a crash before its SQL commit. Check the durable source
        # under the same writer lock as publication and rebuild.
        bound = None
        for grant in (self.root / "published" / project).glob("*"):
            if grant.suffix:
                continue
            data = self.manifest(project, grant.name, grant.read_text())
            if data["links"].get("filed_reference") != links["filed_reference"]:
                continue
            require(bound is None and _binding(data["links"]) == _binding(links), "Conflicting research filing")
            self._verify(data)
            bound = data
        return bound

    def commit(self, project: str, staging: Path, data: dict) -> str:
        """Rename a complete object before making its receipt discoverable in PostgreSQL."""
        key = data["id"]
        grant = self._grant(project, key)
        dest = self.root / "objects" / key
        with self.transaction(write=True) as db:
            if data["kind"] == "research" and (bound := self._bound_research(project, data["links"])):
                self._insert(db, project, bound)
                return bound["id"]
            dest.parent.mkdir(exist_ok=True)
            if dest.exists():
                prior = parse_record((dest / "manifest.json").read_bytes())
                require(prior["id"] == key and digest(prior["identity"]) == key, "Conflicting snapshot")
                require(prior["links"] == data["links"] and prior["format"] == 1, "Conflicting snapshot version")
                self._verify(prior)
                data = prior
            else:
                (staging / "manifest.json").write_text(json.dumps(data, allow_nan=False))
                staging.rename(dest)
            seal = digest(data)
            grant.parent.mkdir(parents=True, exist_ok=True)
            if not grant.exists():
                pending = grant.with_suffix(".pending")
                pending.write_text(seal)
                pending.replace(grant)
            self._insert(db, project, self.manifest(project, key, seal))
        return key

    def revoke(self, project: str, key: str) -> None:
        """Withdraw a project's grant, including across index recovery."""
        with self.transaction(write=True) as db:
            self._grant(project, key).unlink()
            db.execute(
                "DELETE FROM vibe_evidence WHERE archive=%s AND project=%s AND id=%s", (self.namespace, project, key)
            )

    def rebuild(self) -> None:
        """Recreate the projection as one transaction, without market or strategy execution."""
        with self.transaction(write=True) as db:
            db.execute("DELETE FROM vibe_evidence WHERE archive=%s", (self.namespace,))
            for grant in (self.root / "published").glob("prj_*/*"):
                if not grant.suffix:
                    project = grant.parent.name
                    data = self.manifest(project, grant.name, grant.read_text())
                    self._verify(data)
                    self._insert(db, project, data)


def _binding(links: dict) -> tuple:
    market, *events = (entry["snapshot_id"] for entry in links["inputs"])
    return market, set(events), links["cutoff"]
