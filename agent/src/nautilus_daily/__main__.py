"""Run on the Nautilus host with Python 3.11+. Only reads completed runs."""

import argparse
from datetime import date, datetime, timezone
from pathlib import Path

from .contract import DAY, REASONS, Invalid
from .exporter import bind, publish, register


def main() -> None:
    """Bind once, register after successful exit, and export on schedule or by date."""
    parser = argparse.ArgumentParser(description=__doc__)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--root", type=Path, required=True, help="Dedicated publication root"
    )
    common.add_argument("--series", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("bind", parents=[common])
    setup.add_argument("--source", required=True)
    setup.add_argument("--run", type=Path, required=True)
    setup.add_argument("--path", required=True)
    record = commands.add_parser("register", parents=[common])
    record.add_argument("--source", required=True)
    record.add_argument("--registry", type=Path, required=True)
    record.add_argument("--run", type=Path, required=True)
    record.add_argument("--validation", type=Path, required=True)
    record.add_argument("--exit-code", type=int, required=True)
    record.add_argument("--date", type=date.fromisoformat, required=True)
    daily = commands.add_parser("daily", parents=[common])
    daily.add_argument("--registry", type=Path, required=True)
    daily.add_argument("--planned", type=datetime.fromisoformat, required=True)
    backfill = commands.add_parser("backfill", parents=[common])
    backfill.add_argument("--date", type=date.fromisoformat, required=True)
    backfill.add_argument("--reason", choices=REASONS)
    backfill.add_argument("--run-id", help="Disambiguate a registered correction")
    source = backfill.add_mutually_exclusive_group(required=True)
    source.add_argument("--registry", type=Path)
    source.add_argument("--run", type=Path)
    args = parser.parse_args()
    root, series = args.root, args.series
    try:
        if args.command == "bind":
            print(bind(root, series, args.source, args.run, args.path))
        elif args.command == "register":
            register(
                root,
                series,
                args.date,
                args.registry,
                args.run,
                args.validation,
                source=args.source,
                exit_code=args.exit_code,
            )
        elif args.command == "daily":
            if args.planned.tzinfo is None:
                parser.error("--planned requires an explicit timezone")
            day = args.planned.astimezone(timezone.utc).date() - DAY
            print(publish(root, series, day, registry=args.registry) or "waiting")
        else:
            print(
                publish(
                    root,
                    series,
                    args.date,
                    registry=args.registry,
                    run=args.run,
                    reason=args.reason,
                    run_id=args.run_id,
                )
                or "waiting"
            )
    except Invalid as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
