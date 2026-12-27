"""Idempotent, validated import of the Twiggy Genie v1 dataset."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.models import (
    DatasetIntent,
    Dish,
    DishAllergen,
    ImportRun,
    Restaurant,
)
from backend.app.services.dataset import (
    DATASET_VERSION,
    EXPECTED_COUNTS,
    DatasetBundle,
    DatasetValidationError,
    canonical_row_hash,
    export_processed,
    sanitize_description,
    validate_dataset,
)
from backend.app.utils import json_dumps, utcnow

SUPPORTED_IMPORT_FORMATS = {"auto", "json", "csv"}


def _select_rows(bundle: DatasetBundle, source_format: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return canonical rows for the chosen format; validation already proved parity."""
    if source_format not in SUPPORTED_IMPORT_FORMATS:
        raise ValueError(f"Unsupported source format: {source_format}")
    # JSON and CSV are proven identical during validate_dataset. Re-parsing the
    # requested format here keeps the code path explicit if validation evolves.
    dataset_dir = Path(bundle.report.get("_dataset_dir", settings.dataset_dir))
    if source_format == "csv":
        from backend.app.services.dataset import parse_dishes_csv, parse_restaurants_csv

        return parse_restaurants_csv(dataset_dir), parse_dishes_csv(dataset_dir)
    return bundle.restaurants, bundle.dishes


def import_dataset(
    db: Session,
    *,
    dataset_dir: Path | str | None = None,
    archive_path: Path | str | None = None,
    source_format: str = "auto",
    require_archive_signature: bool = False,
    write_processed: bool = True,
    processed_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Validate both formats, reconcile, then transactionally upsert the catalog.

    Safe to run repeatedly: rows are upserted by dataset ID and unchanged rows
    are skipped. User data (accounts, carts, orders) is never touched.
    """
    dataset_dir = Path(dataset_dir) if dataset_dir else settings.dataset_dir
    archive_path = Path(archive_path) if archive_path else settings.dataset_archive
    if source_format not in SUPPORTED_IMPORT_FORMATS:
        raise DatasetValidationError(f"source_format must be one of {sorted(SUPPORTED_IMPORT_FORMATS)}")

    try:
        bundle = validate_dataset(
            dataset_dir,
            archive_path,
            require_archive_signature=require_archive_signature,
        )
    except DatasetValidationError:
        raise
    except Exception as exc:  # malformed values that escape explicit checks
        raise DatasetValidationError("Dataset validation failed", {"reason": str(exc)}) from exc

    # Parse directly from the chosen format so each import path is real.
    if source_format == "csv":
        from backend.app.services.dataset import parse_dishes_csv, parse_restaurants_csv

        restaurants = parse_restaurants_csv(dataset_dir)
        dishes = parse_dishes_csv(dataset_dir)
        format_used = "csv"
    else:
        restaurants = bundle.restaurants
        dishes = bundle.dishes
        format_used = "json" if source_format == "json" or source_format == "auto" else source_format

    started = utcnow()
    stats = {
        "restaurants_inserted": 0,
        "restaurants_updated": 0,
        "restaurants_unchanged": 0,
        "dishes_inserted": 0,
        "dishes_updated": 0,
        "dishes_unchanged": 0,
        "intents_inserted": 0,
        "intents_updated": 0,
        "intents_unchanged": 0,
    }

    try:
        # ---- Restaurants --------------------------------------------------
        existing_restaurants = {r.id: r for r in db.scalars(select(Restaurant)).all()}
        for row in restaurants:
            row_hash = canonical_row_hash(row)
            safe_description, flagged = sanitize_description(row["description"], row["city"], row["cuisine"])
            values = {
                "id": row["id"],
                "name": row["name"],
                "city": row["city"],
                "cuisine": row["cuisine"],
                "raw_description": row["description"],
                "description": safe_description,
                "description_flagged": flagged,
                "lat": float(row["lat"]),
                "lng": float(row["lng"]),
                "rating": float(row["rating"]),
                "open_hours": row["open_hours"],
                "is_open": bool(row["is_open"]),
                "price_band": int(row["price_band"]),
                "dataset_hash": row_hash,
            }
            existing = existing_restaurants.get(row["id"])
            if existing is None:
                db.add(Restaurant(**values))
                stats["restaurants_inserted"] += 1
            elif existing.dataset_hash == row_hash:
                stats["restaurants_unchanged"] += 1
            else:
                for key, value in values.items():
                    if key != "id":
                        setattr(existing, key, value)
                stats["restaurants_updated"] += 1
        db.flush()

        # ---- Dishes + normalized allergens -------------------------------
        existing_dishes = {d.id: d for d in db.scalars(select(Dish)).all()}
        for row in dishes:
            row_hash = canonical_row_hash(row)
            allergen_list = list(row["allergens"])
            existing = existing_dishes.get(row["id"])
            if existing is None:
                dish = Dish(
                    id=row["id"],
                    restaurant_id=row["restaurant_id"],
                    name=row["name"],
                    veg_type=row["veg_type"],
                    jain_friendly=bool(row["jain_friendly"]),
                    spice_level=int(row["spice_level"]),
                    price=int(row["price"]),
                    prep_minutes=int(row["prep_minutes"]),
                    rating=float(row["rating"]),
                    dataset_hash=row_hash,
                    allergen_rows=[
                        DishAllergen(allergen=a, position=i) for i, a in enumerate(allergen_list)
                    ],
                )
                db.add(dish)
                stats["dishes_inserted"] += 1
            elif existing.dataset_hash == row_hash:
                # Hash covers allergens too, so no relationship work is needed.
                stats["dishes_unchanged"] += 1
            else:
                existing.restaurant_id = row["restaurant_id"]
                existing.name = row["name"]
                existing.veg_type = row["veg_type"]
                existing.jain_friendly = bool(row["jain_friendly"])
                existing.spice_level = int(row["spice_level"])
                existing.price = int(row["price"])
                existing.prep_minutes = int(row["prep_minutes"])
                existing.rating = float(row["rating"])
                existing.dataset_hash = row_hash
                existing.allergen_rows = [
                    DishAllergen(allergen=a, position=i) for i, a in enumerate(allergen_list)
                ]
                stats["dishes_updated"] += 1
        db.flush()

        # ---- Original intents (read-only evaluation fixtures) ------------
        existing_intents = {i.id: i for i in db.scalars(select(DatasetIntent)).all()}
        for intent in bundle.intents:
            row_hash = canonical_row_hash(intent)
            profile = intent["profile"]
            existing = existing_intents.get(intent["id"])
            values = {
                "diet": profile["diet"],
                "allergens_json": json_dumps(profile["allergens"]),
                "city": profile["city"],
                "budget": profile.get("budget"),
                "text": intent["text"],
                "expect_json": json_dumps(intent["expect"]),
                "raw_hash": row_hash,
            }
            if existing is None:
                db.add(DatasetIntent(id=intent["id"], **values))
                stats["intents_inserted"] += 1
            elif existing.raw_hash == row_hash:
                stats["intents_unchanged"] += 1
            else:
                for key, value in values.items():
                    setattr(existing, key, value)
                stats["intents_updated"] += 1
        db.flush()

        # ---- Reconcile database contents against the dataset -------------
        db_restaurant_count = db.scalar(select(func.count()).select_from(Restaurant)) or 0
        db_dish_count = db.scalar(select(func.count()).select_from(Dish)) or 0
        db_intent_count = db.scalar(select(func.count()).select_from(DatasetIntent)) or 0
        db_allergen_count = db.scalar(select(func.count()).select_from(DishAllergen)) or 0
        expected_allergen_count = sum(len(d["allergens"]) for d in dishes)
        source_restaurant_ids = {r["id"] for r in restaurants}
        source_dish_ids = {d["id"] for d in dishes}
        extra_restaurant_ids = sorted(set(existing_restaurants) - source_restaurant_ids)
        extra_dish_ids = sorted(set(existing_dishes) - source_dish_ids)
        reconciled = (
            db_restaurant_count == EXPECTED_COUNTS["restaurants"]
            and db_dish_count == EXPECTED_COUNTS["dishes"]
            and db_intent_count == EXPECTED_COUNTS["intents"]
            and db_allergen_count == expected_allergen_count
            and not extra_restaurant_ids
            and not extra_dish_ids
        )
        verification = {
            "restaurants_in_db": db_restaurant_count,
            "dishes_in_db": db_dish_count,
            "intents_in_db": db_intent_count,
            "dish_allergen_rows_in_db": db_allergen_count,
            "dish_allergen_rows_expected": expected_allergen_count,
            "extra_restaurant_ids": extra_restaurant_ids,
            "extra_dish_ids": extra_dish_ids,
            "reconciled": reconciled,
        }
        if not reconciled:
            raise DatasetValidationError(
                "Database catalog does not reconcile with the supplied dataset",
                verification,
            )

        finished = utcnow()
        report = {
            "dataset_version": DATASET_VERSION,
            "dataset_sha256": bundle.dataset_sha256,
            "source_format": source_format,
            "format_used": format_used,
            "counts": bundle.report["counts"],
            "stats": stats,
            "verification": verification,
            "validation_warnings": bundle.report["warnings"],
            "flagged_description_ids": bundle.report["flagged_description_ids"],
            "started_at": started.isoformat() + "Z",
            "finished_at": finished.isoformat() + "Z",
            "duration_ms": round((finished - started).total_seconds() * 1000, 1),
            "status": "success",
        }
        run = ImportRun(
            source_format=format_used,
            dataset_sha256=bundle.dataset_sha256,
            restaurants_count=db_restaurant_count,
            dishes_count=db_dish_count,
            intents_count=db_intent_count,
            status="success",
            report_json=json_dumps(report),
        )
        db.add(run)
        db.commit()
    except Exception:
        db.rollback()
        raise

    if write_processed:
        export_processed(bundle, processed_dir)
        out_dir = Path(processed_dir) if processed_dir else settings.processed_dir
        report_file = out_dir / "import_report.json"
        report_file.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        report["report_file"] = str(report_file)
    return report


def catalog_is_reconciled(db: Session, bundle: DatasetBundle) -> bool:
    latest = db.scalar(select(ImportRun).order_by(ImportRun.id.desc()).limit(1))
    if latest is None or latest.status != "success" or latest.dataset_sha256 != bundle.dataset_sha256:
        return False
    if latest.restaurants_count != EXPECTED_COUNTS["restaurants"]:
        return False
    if latest.dishes_count != EXPECTED_COUNTS["dishes"]:
        return False
    if latest.intents_count != EXPECTED_COUNTS["intents"]:
        return False
    counts = (
        db.scalar(select(func.count()).select_from(Restaurant)) or 0,
        db.scalar(select(func.count()).select_from(Dish)) or 0,
        db.scalar(select(func.count()).select_from(DatasetIntent)) or 0,
    )
    return counts == (
        EXPECTED_COUNTS["restaurants"],
        EXPECTED_COUNTS["dishes"],
        EXPECTED_COUNTS["intents"],
    )


def ensure_seeded(db: Session, *, force: bool = False) -> dict[str, Any]:
    """Import the catalog on first start (or when the dataset changes)."""
    bundle = validate_dataset(settings.dataset_dir, settings.dataset_archive)
    if not force and catalog_is_reconciled(db, bundle):
        return {"status": "already_seeded", "counts": bundle.report["counts"], "dataset_sha256": bundle.dataset_sha256}
    report = import_dataset(db, write_processed=False)
    report["status"] = "seeded"
    return report
