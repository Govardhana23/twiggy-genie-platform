#!/usr/bin/env python
"""Validate the supplied Twiggy Genie v1 dataset (JSON + CSV + archive).

Exit code 0 means the dataset passed every parity, schema and archive check.
Nothing in the catalog is generated or repaired: validation only reports.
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
from backend.app.services.dataset import (  # noqa: E402
    DatasetValidationError,
    export_processed,
    validate_dataset,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate the Twiggy Genie dataset")
    parser.add_argument("--dataset-dir", default=str(settings.dataset_dir), help="Directory with raw JSON/CSV files")
    parser.add_argument("--archive", default=str(settings.dataset_archive), help="Original dataset archive path")
    parser.add_argument(
        "--require-archive-signature",
        action="store_true",
        help="Fail unless the archive SHA-256 matches the original pinned hash",
    )
    parser.add_argument(
        "--export-processed",
        action="store_true",
        help="Also write normalized processed artifacts to dataset/processed",
    )
    parser.add_argument("--processed-dir", default=str(settings.processed_dir))
    parser.add_argument("--json", action="store_true", help="Print the full report as JSON")
    args = parser.parse_args(argv)

    try:
        bundle = validate_dataset(
            Path(args.dataset_dir),
            Path(args.archive),
            require_archive_signature=args.require_archive_signature,
        )
    except DatasetValidationError as exc:
        print(json.dumps(exc.to_payload(), indent=2, ensure_ascii=False), file=sys.stderr)
        return 1

    report = bundle.report
    if args.export_processed:
        written = export_processed(bundle, args.processed_dir)

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        counts = report["counts"]
        archive = report.get("archive") or {}
        expected_archive = "c05d33d4d9099778d618b759b38c6c995690047e83b50cb12ba56ad35ce5c68f"
        print("Dataset OK")
        print(f"  version:            {report['dataset_version']}")
        print(f"  dataset_sha256:     {report['dataset_sha256']}")
        print(f"  archive_sha256:     {archive.get('archive_sha256')}")
        print(f"  archive_matches:    {archive.get('archive_sha256') == expected_archive and bool(archive.get('entries_match'))}")
        print(f"  restaurants:        {counts['restaurants']}")
        print(f"  dishes:             {counts['dishes']}")
        print(f"  intents:            {counts['intents']}")
        print(f"  json_csv_mismatches:{report['json_csv_mismatches']}")
        print(f"  closed_restaurants: {report['closed_restaurants']}")
        print(f"  flagged_descriptions:{report['flagged_description_count']} {report['flagged_description_ids']}")
        print(f"  warnings:           {len(report['warnings'])}")
        for warning in report["warnings"][:5]:
            text = warning.get("message") if isinstance(warning, dict) else str(warning)
            print(f"    - {text}")
        if args.export_processed:
            print(f"  processed written:  {len([k for k in written if k not in {'manifest'}])} files -> {args.processed_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
