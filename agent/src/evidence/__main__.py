"""Operator-only publication of an offline sample or recovery of the project evidence index."""

import argparse
from pathlib import Path

from src.config.evidence import evidence_settings
from src.nautilus_daily.contract import parse_record, require
from src.projects.shared import get_store

from .store import EvidenceStore


def main() -> None:
    """Publish an explicit market/disclosure bundle or rebuild from local receipts."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("rebuild")
    publish = commands.add_parser("publish")
    publish.add_argument("--project", required=True)
    publish.add_argument("file", type=Path)
    args = parser.parse_args()
    store = EvidenceStore(*evidence_settings())
    if args.action == "rebuild":
        store.rebuild()
        return
    project = get_store().get_project(args.project)
    require(project and project.status == "active", "Missing or archived project")
    bundle = parse_record(args.file.read_bytes())
    kind = bundle.pop("kind")
    if kind == "catalog":
        result = store.publish_market(args.project, **bundle)
    elif kind == "research":
        result = store.register_research(args.project, **bundle)
    else:
        result = store.publish_events(args.project, kind=kind, **bundle)
    print(result)


if __name__ == "__main__":
    main()
