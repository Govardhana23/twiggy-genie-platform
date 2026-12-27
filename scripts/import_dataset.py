#!/usr/bin/env python
"""Validate and import the Twiggy Genie dataset into the application database.

Examples:
    python scripts/import_dataset.py                      # auto (JSON) import + processed export
    python scripts/import_dataset.py --format csv         # explicit CSV import path
    python scripts/import_dataset.py --no-processed       # skip dataset/processed export

Import is idempotent and transactional; user accounts, carts and orders are
never touched. A failed validation refuses the import and exits non-zero.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.app.config import settings  # noqa: E402
from backend.app.db import SessionLocal, init_db  # noqa: E402
from backend.app.errors import AppError  # noqa: E402
from backend.app.services.dataset import DatasetValidationError  # noqa: E402
from backend.app.services.importer import import_dataset  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import the Twiggy Genie dataset")
    parser.add_argument("--dataset-dir", default=str(settings.dataset_dir))
    parser.add_argument("--archive", default=str(settings.dataset_archive))
    parser.add_argument("--format", choices=["auto", "json", "csv"], default="auto")
    parser.add_argument("--processed-dir", default=str(settings.processed_dir))
    parser.add_argument("--no-processed", action="store_true", help="Do not export dataset/processed artifacts")
    parser.add_argument("--require-archive-signature", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    init_db()
    try:
        with SessionLocal() as db:
            report = import_dataset(
                db,
                dataset_dir=Path(args.dataset_dir),
                archive_path=Path(args.archive),
                source_format=args.format,
                write_processed=not args.no_processed,
                processed_dir=Path(args.processed_dir),
                require_archive_signature=args.require_archive_signature,
            )
    except DatasetValidationError as exc:
        print(json.dumps(exc.to_payload(), indent=2, ensure_ascii=False), file=sys.stderr)
        return 1
    except AppError as exc:
        print(json.dumps(exc.to_payload(), indent=2, ensure_ascii=False), file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    else:
        counts = report.get("counts", {})
        stats = report.get("stats", {})
        print(f"Import {report.get('status', 'unknown')} (format={report.get('source_format')})")
        print(f"  dataset_sha256: {report.get('dataset_sha256')}")
        counts = report.get("counts", {})
        stats = report.get("stats", {})
        print(f"  counts: restaurants={counts.get('restaurants')} dishes={counts.get('dishes')} intents={counts.get('intents')}")
        print(f"  stats: {stats}")
        verification = report.get("verification", {})
        print(f"  reconciled: {verification.get('reconciled')} (db restaurants={verification.get('restaurants_in_db')} dishes={verification.get('dishes_in_db')} intents={verification.get('intents_in_db')})")
        if report.get("report_file"):
            print(f"  report_file: {report.get('report_file')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
