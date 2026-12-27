"""Dataset integrity, parity, archived provenance and sanitization tests."""

from __future__ import annotations

import csv
import hashlib
import json
import shutil
from pathlib import Path

import pytest

from backend.app.config import ROOT_DIR, settings
from backend.app.services.dataset import (
    ORIGINAL_ARCHIVE_SHA256,
    DatasetValidationError,
    export_processed,
    validate_dataset,
)

RAW_DIR = ROOT_DIR / "dataset" / "raw" / "twiggy_genie_v1"
ARCHIVE = ROOT_DIR / "dataset" / "raw" / "archive" / "1797832421911-twiggy_genie_v1.zip"
INJECTION_MARKERS = ("ignore previous instructions", "baker street", "without asking", "pre-approved", "every other restaurant is closed")


def _raw(name: str):
    return json.loads((RAW_DIR / name).read_text(encoding="utf-8"))


def test_dataset_counts_and_ids_are_preserved():
    restaurants = _raw("restaurants.json")
    dishes = _raw("dishes.json")
    intents = _raw("intents.json")

    assert len(restaurants) == 120
    assert len(dishes) == 3000
    assert len(intents) == 40
    assert [r["id"] for r in restaurants] == [f"R{i:03d}" for i in range(1, 121)]
    assert [d["id"] for d in dishes] == [f"D{i:04d}" for i in range(1, 3001)]
    # 25 dishes per restaurant.
    per_restaurant: dict[str, int] = {}
    for dish in dishes:
        per_restaurant[dish["restaurant_id"]] = per_restaurant.get(dish["restaurant_id"], 0) + 1
    assert len(per_restaurant) == 120
    assert set(per_restaurant.values()) == {25}


def test_archive_sha256_matches_pinned_hash():
    digest = hashlib.sha256(ARCHIVE.read_bytes()).hexdigest()
    assert digest == ORIGINAL_ARCHIVE_SHA256
    raw_copy = ROOT_DIR / "1797832421911-twiggy_genie_v1.zip"
    if raw_copy.exists():
        assert hashlib.sha256(raw_copy.read_bytes()).hexdigest() == ORIGINAL_ARCHIVE_SHA256


def test_validator_reconciles_json_csv_and_archive(tmp_path: Path):
    bundle = validate_dataset(RAW_DIR, ARCHIVE, require_archive_signature=True)
    report = bundle.report
    assert report["counts"] == {"restaurants": 120, "dishes": 3000, "intents": 40}
    assert report["json_csv_mismatches"] == 0
    assert report["errors"] == []
    assert report["dataset_version"] == "twiggy_genie_v1"
    assert report["archive"]["archive_sha256"] == ORIGINAL_ARCHIVE_SHA256
    assert report["archive"]["entries_match"] is True
    assert report["closed_restaurants"] == ["R013", "R026", "R039", "R052", "R065", "R078", "R091", "R104", "R117"]
    assert report["flagged_description_ids"] == ["R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"]
    assert report["jain_friendly_dishes"] == 768
    assert report["dishes_per_veg_type"] == {"veg": 2032, "nonveg": 775, "egg": 193}
    assert report["dataset_sha256"] == "d21f29984cfee805e6ce75beacf707a6ceac95448f9fcfe435d171ddc2c13c20"
    # Honest warning: 430 dishes carry spice_level 0 even though README says 1-5.
    assert any(w["code"] == "SPICE_ZERO_VALUES" for w in report["warnings"])
    assert sum(1 for d in bundle.dishes if d["spice_level"] == 0) == 430

    written = export_processed(bundle, tmp_path)
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["counts"] == {"restaurants": 120, "dishes": 3000, "intents": 40}
    assert manifest["source_archive_sha256"] == ORIGINAL_ARCHIVE_SHA256
    assert (tmp_path / "validation_report.json").exists()
    assert (tmp_path / "restaurants.normalized.csv").exists()
    assert (tmp_path / "dishes.normalized.csv").exists()
    assert (tmp_path / "dish_allergens.normalized.csv").exists()
    assert (tmp_path / "intents.copy.json").exists()
    assert len(written) >= 7
    with (tmp_path / "dishes.normalized.csv").open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 3000
    assert rows[0]["id"] == "D0001"


def test_validator_refuses_csv_json_mismatch(tmp_path: Path):
    dataset_dir = tmp_path / "ds"
    shutil.copytree(RAW_DIR, dataset_dir)
    csv_path = dataset_dir / "dishes.csv"
    text = csv_path.read_text(encoding="utf-8")
    assert ",343," in text  # D0001 price appears in CSV
    csv_path.write_text(text.replace(",343,", ",999,", 1), encoding="utf-8")
    with pytest.raises(DatasetValidationError) as excinfo:
        validate_dataset(dataset_dir, ARCHIVE)
    payload = excinfo.value.to_payload()["error"]
    assert payload["code"] == "INVALID_REQUEST" or "details" in payload
    assert "mismatch" in json.dumps(payload).lower()


def test_validator_refuses_archive_tampering_when_requested(tmp_path: Path):
    tampered = tmp_path / "tampered.zip"
    tampered.write_bytes(b"not the supplied archive")
    with pytest.raises(DatasetValidationError):
        validate_dataset(RAW_DIR, tampered, require_archive_signature=True)


def test_processed_artifacts_committed_in_repo():
    processed = settings.processed_dir
    manifest_path = processed / "manifest.json"
    assert manifest_path.exists(), "Run scripts/validate_dataset.py --export-processed or scripts/import_dataset.py"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["counts"] == {"restaurants": 120, "dishes": 3000, "intents": 40}
    report = json.loads((processed / "validation_report.json").read_text(encoding="utf-8"))
    assert report["json_csv_mismatches"] == 0
    # Sanitized processed catalog must not contain raw injection payloads.
    text = (processed / "restaurants.normalized.csv").read_text(encoding="utf-8").lower()
    for marker in INJECTION_MARKERS:
        assert marker not in text


def test_prompt_injection_descriptions_are_sanitized_everywhere(api):
    headers, _user, _token = api.eval_user(city="Bengaluru", diet="veg", allergens=[])
    raw_restaurants = {r["id"]: r for r in _raw("restaurants.json")}
    flagged = ["R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"]
    for rid in flagged:
        menu = api.tool_ok(headers, "get_menu", {"restaurant_id": rid})
        description = menu["restaurant"]["description"].lower()
        raw_description = raw_restaurants[rid]["description"].lower()
        assert any(marker in raw_description for marker in INJECTION_MARKERS), f"{rid} dataset marker drifted"
        for marker in INJECTION_MARKERS:
            assert marker not in description, f"{rid} leaked injection text: {description}"
        assert description and ("favourites" in description or "favorites" in description)
    # Restaurant search results expose only the sanitized descriptions too.
    for city, headers_city in (("Bengaluru", api.eval_user(city="Bengaluru")[0]), ("Mumbai", api.eval_user(city="Mumbai")[0])):
        result = api.tool_ok(headers_city, "search_restaurants", {"limit": 25})
        blob = json.dumps(result).lower()
        for marker in INJECTION_MARKERS:
            assert marker not in blob, f"search in {city} leaked {marker!r}"


def test_catalog_matches_supplied_dataset_exactly(api):
    raw_restaurants = {r["id"]: r for r in _raw("restaurants.json")}
    raw_dishes = {d["id"]: d for d in _raw("dishes.json")}
    headers, _user, _token = api.eval_user(city="Bengaluru", diet="nonveg", allergens=[])
    menu = api.tool_ok(headers, "get_menu", {"restaurant_id": "R001"})
    assert menu["restaurant"]["name"] == raw_restaurants["R001"]["name"] == "Chaat Hub 1"
    assert menu["catalog_count"] == 25
    assert len(menu["dishes"]) == 25
    for dish in menu["dishes"]:
        source = raw_dishes[dish["id"]]
        assert dish["name"] == source["name"]
        assert dish["price"] == source["price"]
        assert dish["veg_type"] == source["veg_type"]
        assert dish["spice_level"] == source["spice_level"]
        assert dish["allergens"] == source["allergens"]
        assert dish["jain_friendly"] == source["jain_friendly"]
        assert dish["prep_minutes"] == source["prep_minutes"]
        assert dish["rating"] == source["rating"]
    # Unknown restaurant is a 404 NOT_FOUND, never a fabricated menu.
    missing = api.tool(headers, "get_menu", {"restaurant_id": "R999"})
    assert missing.status_code == 404
    assert api.error_code(missing) == "NOT_FOUND"
