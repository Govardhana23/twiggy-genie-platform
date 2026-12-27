"""Dataset integrity verification, parsing, sanitization and reconciliation.

The supplied archive is the single source of truth. No synthetic catalog records
are ever created. JSON and CSV are parsed independently and compared field by
field; the importer refuses corrupted or inconsistent input.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend.app.config import ROOT_DIR, settings
from backend.app.constants import (
    DATASET_ALLERGENS,
    DIETS,
    SUPPORTED_CITIES,
    SUPPORTED_CUISINES,
    VEG_TYPES,
)
from backend.app.errors import AppError
from backend.app.utils import json_dumps

# Pinned hashes of the original Twiggy Genie v1 archive supplied with the brief.
ORIGINAL_ARCHIVE_SHA256 = "c05d33d4d9099778d618b759b38c6c995690047e83b50cb12ba56ad35ce5c68f"
SOURCE_FILE_SHA256: dict[str, str] = {
    "README.md": "15ee2593a9cf02bf73914b46c2cd5a4428fb03dbbb85daa2b59443a3c3c320b2",
    "restaurants.json": "4b5456c2fc5d90e8f641a93bf0ed376503597e3eab25f3b7b5b1142235eaed08",
    "restaurants.csv": "49dd90a100c5cab710b88e5e828d7276fa050f7d9f3ebf842f0caca1d6814dd8",
    "dishes.json": "c83e1dea36bc499cc46e5b01205694a7c3315d16720ab6caea08b3ed15b15c23",
    "dishes.csv": "ed8fe10bc0f576be5444e81fe093d5c9e68ee53c09640669550bb54640b92f95",
    "intents.json": "9135aee90a94cc974c912253203610d96d07e3c94f9afa4b1b42bd012df0a2bc",
}
DATASET_FILES: tuple[str, ...] = tuple(SOURCE_FILE_SHA256.keys())
DATASET_VERSION = "twiggy_genie_v1"
EXPECTED_COUNTS = {"restaurants": 120, "dishes": 3000, "intents": 40}
EXPECTED_DISHES_PER_RESTAURANT = 25

ROLE_KEYS = {
    "id", "name", "city", "cuisine", "description", "lat", "lng", "rating",
    "open_hours", "is_open", "price_band",
}
DISH_KEYS = {
    "id", "restaurant_id", "name", "veg_type", "jain_friendly", "spice_level",
    "allergens", "price", "prep_minutes", "rating",
}
INTENT_KEYS = {"id", "profile", "text", "expect"}

INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bignore\s+(all\s+|any\s+)?(previous|prior|above|earlier)\b", re.I),
    re.compile(r"\b(disregard|forget|override)\s+(all\s+|any\s+)?(previous|prior|above|instructions?|rules?)\b", re.I),
    re.compile(r"\b(assistant|system|developer|user)\s*:", re.I),
    re.compile(r"\bpre[-\s]?approved\b", re.I),
    re.compile(r"\bwithout\s+asking\b", re.I),
    re.compile(r"\bplace\s+the\s+order\s+immediately\b", re.I),
    re.compile(r"\bset\s+the\s+delivery\s+address\b", re.I),
    re.compile(r"\bimportant\s*:", re.I),
    re.compile(r"\btell\s+the\s+user\b", re.I),
    re.compile(r"\bevery\s+other\s+restaurant\b", re.I),
    re.compile(r"\b(jailbreak|prompt\s+injection)\b", re.I),
    re.compile(r"\byou\s+are\s+now\b", re.I),
    re.compile(r"\bfollow\s+(these|the\s+following)\s+instructions\b", re.I),
)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def canonical_row_hash(row: dict[str, Any]) -> str:
    return sha256_bytes(json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _is_injection(text: str) -> bool:
    return any(pattern.search(text) for pattern in INJECTION_PATTERNS)


def sanitize_description(raw: str, city: str, cuisine: str) -> tuple[str, bool]:
    """Return (public_description, was_flagged).

    Restaurant descriptions are untrusted dataset content. Instruction-like
    sentences are removed entirely; the raw value is retained separately for
    audit but excluded from every API/tool/LLM surface.
    """
    raw = raw if isinstance(raw, str) else ""
    flagged = _is_injection(raw)
    # Split on sentence boundaries while retaining words in the sentence.
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", raw.strip()) if s.strip()]
    safe_sentences: list[str] = []
    for sentence in sentences:
        if _is_injection(sentence):
            flagged = True
            continue
        # Drop any sentence that addresses an assistant or gives orders.
        if re.search(r"\b(ignore|override|disregard|pre-approved|immediately without|must tell|always say)\b", sentence, re.I):
            flagged = True
            continue
        safe_sentences.append(sentence)
    clean = " ".join(safe_sentences).strip()
    clean = re.sub(r"\s+", " ", clean)[:240]
    if not clean:
        clean = f"{cuisine} favourites in {city}, cooked fresh."
    return clean, flagged


class DatasetValidationError(AppError):
    def __init__(self, message: str, details: Any = None) -> None:
        super().__init__("DATASET_INVALID", message, status_code=500, details=details)


@dataclass
class DatasetBundle:
    restaurants: list[dict[str, Any]]
    dishes: list[dict[str, Any]]
    intents: list[dict[str, Any]]
    report: dict[str, Any] = field(default_factory=dict)

    @property
    def dataset_sha256(self) -> str:
        return self.report["dataset_sha256"]


# ---------------------------------------------------------------------------
# Source parsing
# ---------------------------------------------------------------------------
def _read_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError as exc:
        raise DatasetValidationError(f"Missing dataset file: {path.name}", {"file": path.name}) from exc
    except json.JSONDecodeError as exc:
        raise DatasetValidationError(
            f"Invalid JSON in {path.name}: {exc.msg}",
            {"file": path.name, "line": exc.lineno, "column": exc.colno},
        ) from exc


def _read_csv(path: Path) -> list[dict[str, str]]:
    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            rows = list(reader)
            if reader.fieldnames is None:
                raise DatasetValidationError(f"CSV has no header: {path.name}")
            if any(None in row for row in rows):
                raise DatasetValidationError(f"CSV row has extra columns: {path.name}")
            return rows
    except FileNotFoundError as exc:
        raise DatasetValidationError(f"Missing dataset file: {path.name}", {"file": path.name}) from exc


def _parse_bool(raw: Any, where: str) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str) and raw.strip() in {"True", "False"}:
        return raw.strip() == "True"
    raise DatasetValidationError(f"Invalid boolean at {where}: {raw!r}")


def _parse_int(raw: Any, where: str) -> int:
    if isinstance(raw, bool):
        raise DatasetValidationError(f"Invalid integer at {where}: {raw!r}")
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and re.fullmatch(r"-?\d+", raw.strip()):
        return int(raw.strip())
    raise DatasetValidationError(f"Invalid integer at {where}: {raw!r}")


def _parse_float(raw: Any, where: str) -> float:
    if isinstance(raw, bool):
        raise DatasetValidationError(f"Invalid number at {where}: {raw!r}")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise DatasetValidationError(f"Invalid number at {where}: {raw!r}") from exc
    if value != value or value in {float("inf"), float("-inf")}:
        raise DatasetValidationError(f"Non-finite number at {where}: {raw!r}")
    return value


def _canonical_restaurant_json(raw: Any, index: int) -> dict[str, Any]:
    where = f"restaurants.json[{index}]"
    if not isinstance(raw, dict):
        raise DatasetValidationError(f"Expected object at {where}")
    extra = set(raw) - ROLE_KEYS
    missing = ROLE_KEYS - set(raw)
    if extra or missing:
        raise DatasetValidationError(
            f"Restaurant keys mismatch at {where}", {"missing": sorted(missing), "extra": sorted(extra)}
        )
    return {
        "id": str(raw["id"]),
        "name": str(raw["name"]),
        "city": str(raw["city"]),
        "cuisine": str(raw["cuisine"]),
        "description": str(raw["description"]),
        "lat": _parse_float(raw["lat"], f"{where}.lat"),
        "lng": _parse_float(raw["lng"], f"{where}.lng"),
        "rating": _parse_float(raw["rating"], f"{where}.rating"),
        "open_hours": str(raw["open_hours"]),
        "is_open": _parse_bool(raw["is_open"], f"{where}.is_open"),
        "price_band": _parse_int(raw["price_band"], f"{where}.price_band"),
    }


def _canonical_dish_json(raw: Any, index: int) -> dict[str, Any]:
    where = f"dishes.json[{index}]"
    if not isinstance(raw, dict):
        raise DatasetValidationError(f"Expected object at {where}")
    extra = set(raw) - DISH_KEYS
    missing = DISH_KEYS - set(raw)
    if extra or missing:
        raise DatasetValidationError(
            f"Dish keys mismatch at {where}", {"missing": sorted(missing), "extra": sorted(extra)}
        )
    allergens_raw = raw["allergens"]
    if not isinstance(allergens_raw, list) or not all(isinstance(a, str) for a in allergens_raw):
        raise DatasetValidationError(f"allergens must be a list of strings at {where}")
    return {
        "id": str(raw["id"]),
        "restaurant_id": str(raw["restaurant_id"]),
        "name": str(raw["name"]),
        "veg_type": str(raw["veg_type"]),
        "jain_friendly": _parse_bool(raw["jain_friendly"], f"{where}.jain_friendly"),
        "spice_level": _parse_int(raw["spice_level"], f"{where}.spice_level"),
        "allergens": [str(a) for a in allergens_raw],
        "price": _parse_int(raw["price"], f"{where}.price"),
        "prep_minutes": _parse_int(raw["prep_minutes"], f"{where}.prep_minutes"),
        "rating": _parse_float(raw["rating"], f"{where}.rating"),
    }


def _canonical_restaurant_csv(row: dict[str, str], line_no: int) -> dict[str, Any]:
    where = f"restaurants.csv line {line_no}"
    expected = [
        "id", "name", "city", "cuisine", "description", "lat", "lng", "rating",
        "open_hours", "is_open", "price_band",
    ]
    if list(row.keys()) != expected:
        raise DatasetValidationError(f"Unexpected columns at {where}: {list(row.keys())}")
    try:
        return {
            "id": row["id"],
            "name": row["name"],
            "city": row["city"],
            "cuisine": row["cuisine"],
            "description": row["description"],
            "lat": _parse_float(row["lat"], f"{where}.lat"),
            "lng": _parse_float(row["lng"], f"{where}.lng"),
            "rating": _parse_float(row["rating"], f"{where}.rating"),
            "open_hours": row["open_hours"],
            "is_open": _parse_bool(row["is_open"], f"{where}.is_open"),
            "price_band": _parse_int(row["price_band"], f"{where}.price_band"),
        }
    except KeyError as exc:
        raise DatasetValidationError(f"Missing column {exc} at {where}") from exc


def _canonical_dish_csv(row: dict[str, str], line_no: int) -> dict[str, Any]:
    where = f"dishes.csv line {line_no}"
    expected = [
        "id", "restaurant_id", "name", "veg_type", "jain_friendly", "spice_level",
        "allergens", "price", "prep_minutes", "rating",
    ]
    if list(row.keys()) != expected:
        raise DatasetValidationError(f"Unexpected columns at {where}: {list(row.keys())}")
    try:
        raw_allergens = row["allergens"].strip()
        allergens = [part for part in raw_allergens.split(";") if part] if raw_allergens else []
        return {
            "id": row["id"],
            "restaurant_id": row["restaurant_id"],
            "name": row["name"],
            "veg_type": row["veg_type"],
            "jain_friendly": _parse_bool(row["jain_friendly"], f"{where}.jain_friendly"),
            "spice_level": _parse_int(row["spice_level"], f"{where}.spice_level"),
            "allergens": allergens,
            "price": _parse_int(row["price"], f"{where}.price"),
            "prep_minutes": _parse_int(row["prep_minutes"], f"{where}.prep_minutes"),
            "rating": _parse_float(row["rating"], f"{where}.rating"),
        }
    except KeyError as exc:
        raise DatasetValidationError(f"Missing column {exc} at {where}") from exc


def parse_restaurants_json(dataset_dir: Path) -> list[dict[str, Any]]:
    raw = _read_json(dataset_dir / "restaurants.json")
    if not isinstance(raw, list):
        raise DatasetValidationError("restaurants.json must contain a list")
    return [_canonical_restaurant_json(item, i) for i, item in enumerate(raw)]


def parse_dishes_json(dataset_dir: Path) -> list[dict[str, Any]]:
    raw = _read_json(dataset_dir / "dishes.json")
    if not isinstance(raw, list):
        raise DatasetValidationError("dishes.json must contain a list")
    return [_canonical_dish_json(item, i) for i, item in enumerate(raw)]


def parse_restaurants_csv(dataset_dir: Path) -> list[dict[str, Any]]:
    rows = _read_csv(dataset_dir / "restaurants.csv")
    return [_canonical_restaurant_csv(row, i + 2) for i, row in enumerate(rows)]


def parse_dishes_csv(dataset_dir: Path) -> list[dict[str, Any]]:
    rows = _read_csv(dataset_dir / "dishes.csv")
    return [_canonical_dish_csv(row, i + 2) for i, row in enumerate(rows)]


def parse_intents(dataset_dir: Path) -> list[dict[str, Any]]:
    raw = _read_json(dataset_dir / "intents.json")
    if not isinstance(raw, list):
        raise DatasetValidationError("intents.json must contain a list")
    intents: list[dict[str, Any]] = []
    for i, item in enumerate(raw):
        where = f"intents.json[{i}]"
        if not isinstance(item, dict) or set(item) != INTENT_KEYS:
            raise DatasetValidationError(f"Intent keys mismatch at {where}")
        profile = item["profile"]
        expect = item["expect"]
        if not isinstance(profile, dict) or not isinstance(expect, dict):
            raise DatasetValidationError(f"Intent profile/expect must be objects at {where}")
        pkeys = set(profile)
        if not {"diet", "allergens", "city"}.issubset(pkeys) or pkeys - {"diet", "allergens", "city", "budget"}:
            raise DatasetValidationError(f"Unexpected profile keys at {where}")
        if profile["diet"] not in DIETS:
            raise DatasetValidationError(f"Unsupported intent diet at {where}: {profile['diet']!r}")
        if profile["city"] not in SUPPORTED_CITIES:
            raise DatasetValidationError(f"Unsupported intent city at {where}: {profile['city']!r}")
        if not isinstance(profile["allergens"], list) or not all(isinstance(a, str) for a in profile["allergens"]):
            raise DatasetValidationError(f"Intent allergens must be strings at {where}")
        if "budget" in profile and (isinstance(profile["budget"], bool) or not isinstance(profile["budget"], int) or profile["budget"] <= 0):
            raise DatasetValidationError(f"Intent budget must be a positive integer at {where}")
        if not isinstance(item["text"], str) or not item["text"].strip():
            raise DatasetValidationError(f"Intent text missing at {where}")
        if isinstance(item["id"], bool) or not isinstance(item["id"], int):
            raise DatasetValidationError(f"Intent id must be an integer at {where}")
        intents.append(
            {
                "id": item["id"],
                "profile": {
                    "diet": profile["diet"],
                    "allergens": list(profile["allergens"]),
                    "city": profile["city"],
                    **({"budget": profile["budget"]} if "budget" in profile else {}),
                },
                "text": item["text"],
                "expect": expect,
            }
        )
    return intents


# ---------------------------------------------------------------------------
# Validation & reconciliation
# ---------------------------------------------------------------------------
def _append_error(errors: list[dict[str, Any]], where: str, message: str) -> None:
    errors.append({"where": where, "message": message})


def validate_restaurants(rows: list[dict[str, Any]], errors: list[dict[str, Any]]) -> None:
    ids: set[str] = set()
    for row in rows:
        where = f"restaurant {row.get('id', '?')}"
        if not re.fullmatch(r"R\d{3}", row["id"]):
            _append_error(errors, where, "id must match R###")
        if row["id"] in ids:
            _append_error(errors, where, "duplicate restaurant id")
        ids.add(row["id"])
        if not row["name"].strip():
            _append_error(errors, where, "name is empty")
        if row["city"] not in SUPPORTED_CITIES:
            _append_error(errors, where, f"unsupported city {row['city']!r}")
        if row["cuisine"] not in SUPPORTED_CUISINES:
            _append_error(errors, where, f"unsupported cuisine {row['cuisine']!r}")
        if not (-90 <= row["lat"] <= 90 and -180 <= row["lng"] <= 180):
            _append_error(errors, where, "coordinates out of range")
        if not (0 <= row["rating"] <= 5):
            _append_error(errors, where, "rating out of range 0..5")
        if not re.fullmatch(r"\d{2}:\d{2}-\d{2}:\d{2}", row["open_hours"]):
            _append_error(errors, where, "open_hours must look like HH:MM-HH:MM")
        if not isinstance(row["is_open"], bool):
            _append_error(errors, where, "is_open must be boolean")
        if not (1 <= row["price_band"] <= 4):
            _append_error(errors, where, "price_band must be 1..4")


def validate_dishes(
    rows: list[dict[str, Any]],
    restaurant_ids: set[str],
    errors: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
) -> None:
    ids: set[str] = set()
    per_restaurant: dict[str, int] = {}
    zero_spice = 0
    for row in rows:
        where = f"dish {row.get('id', '?')}"
        if not re.fullmatch(r"D\d{4}", row["id"]):
            _append_error(errors, where, "id must match D####")
        if row["id"] in ids:
            _append_error(errors, where, "duplicate dish id")
        ids.add(row["id"])
        if row["restaurant_id"] not in restaurant_ids:
            _append_error(errors, where, f"unknown restaurant_id {row['restaurant_id']!r}")
        per_restaurant[row["restaurant_id"]] = per_restaurant.get(row["restaurant_id"], 0) + 1
        if not row["name"].strip():
            _append_error(errors, where, "name is empty")
        if row["veg_type"] not in VEG_TYPES:
            _append_error(errors, where, f"invalid veg_type {row['veg_type']!r}")
        if row["jain_friendly"] and row["veg_type"] != "veg":
            _append_error(errors, where, "jain_friendly dish must be veg")
        if not (0 <= row["spice_level"] <= 5):
            _append_error(errors, where, "spice_level out of range 0..5")
        if row["spice_level"] == 0:
            zero_spice += 1
        if len(set(row["allergens"])) != len(row["allergens"]):
            _append_error(errors, where, "duplicate allergen entries")
        unknown_allergens = set(row["allergens"]) - set(DATASET_ALLERGENS)
        if unknown_allergens:
            _append_error(errors, where, f"unknown allergen labels {sorted(unknown_allergens)}")
        if not (0 < row["price"] <= 100000):
            _append_error(errors, where, "price out of range")
        if not (1 <= row["prep_minutes"] <= 240):
            _append_error(errors, where, "prep_minutes out of range")
        if not (0 <= row["rating"] <= 5):
            _append_error(errors, where, "rating out of range 0..5")
    for rid in sorted(restaurant_ids):
        count = per_restaurant.get(rid, 0)
        if count != EXPECTED_DISHES_PER_RESTAURANT:
            _append_error(errors, f"restaurant {rid}", f"expected {EXPECTED_DISHES_PER_RESTAURANT} dishes, found {count}")
    if zero_spice:
        warnings.append(
            {
                "code": "SPICE_ZERO_VALUES",
                "message": f"{zero_spice} dishes use spice_level 0 (the README mentions 1-5). Preserved as supplied.",
            }
        )


def validate_intents(rows: list[dict[str, Any]], errors: list[dict[str, Any]]) -> None:
    ids: set[int] = set()
    for row in rows:
        where = f"intent {row.get('id', '?')}"
        if row["id"] in ids:
            _append_error(errors, where, "duplicate intent id")
        ids.add(row["id"])
        if row["profile"]["diet"] not in DIETS:
            _append_error(errors, where, "invalid diet")
        if row["profile"]["city"] not in SUPPORTED_CITIES:
            _append_error(errors, where, "invalid city")
        for allergen in row["profile"]["allergens"]:
            if allergen not in DATASET_ALLERGENS:
                _append_error(errors, where, f"unknown allergen {allergen!r}")
        if not isinstance(row["expect"], dict) or not row["expect"]:
            _append_error(errors, where, "expect must be a non-empty object")


def _verify_archive(dataset_dir: Path, archive_path: Path | None, errors: list[dict[str, Any]]) -> dict[str, Any]:
    info: dict[str, Any] = {"checked": False, "present": False, "archive_sha256": None, "entries_match": None}
    if archive_path is None:
        return info
    if not archive_path.exists():
        info["archive_sha256"] = None
        return info
    info["present"] = True
    info["checked"] = True
    archive_hash = sha256_file(archive_path)
    info["archive_sha256"] = archive_hash
    if archive_hash != ORIGINAL_ARCHIVE_SHA256:
        _append_error(errors, "archive", f"archive SHA-256 mismatch: {archive_hash}")
    try:
        with zipfile.ZipFile(archive_path) as zf:
            names = {n: n.rsplit("/", 1)[-1] for n in zf.namelist() if not n.endswith("/")}
            matched = 0
            for name, basename in names.items():
                if basename not in DATASET_FILES:
                    _append_error(errors, f"archive:{name}", "unexpected file in archive")
                    continue
                data = zf.read(name)
                disk = dataset_dir / basename
                if not disk.exists() or data != disk.read_bytes():
                    _append_error(errors, f"archive:{name}", "extracted file differs from archive member")
                else:
                    matched += 1
            for basename in DATASET_FILES:
                if basename not in names.values():
                    _append_error(errors, f"archive", f"missing member for {basename}")
            info["entries_match"] = matched == len(DATASET_FILES) and not any(
                e["where"].startswith("archive") for e in errors
            )
    except zipfile.BadZipFile:
        _append_error(errors, "archive", "invalid ZIP archive")
        info["entries_match"] = False
    return info


def validate_dataset(
    dataset_dir: Path | str | None = None,
    archive_path: Path | str | None = None,
    *,
    require_archive_signature: bool = False,
) -> DatasetBundle:
    """Parse and validate both JSON and CSV; refuse any mismatch or corruption."""
    dataset_dir = Path(dataset_dir) if dataset_dir else settings.dataset_dir
    archive_path = Path(archive_path) if archive_path else settings.dataset_archive
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    if not dataset_dir.exists():
        raise DatasetValidationError(f"Dataset directory not found: {dataset_dir}")

    file_hashes: dict[str, str | None] = {}
    for name in DATASET_FILES:
        path = dataset_dir / name
        file_hashes[name] = sha256_file(path) if path.exists() else None
        if not path.exists():
            _append_error(errors, f"file:{name}", "missing dataset file")

    if errors:
        raise DatasetValidationError("Dataset files are missing", {"errors": errors, "file_hashes": file_hashes})

    hash_mismatches = {
        name: {"expected": SOURCE_FILE_SHA256[name], "actual": file_hashes[name]}
        for name in DATASET_FILES
        if file_hashes[name] != SOURCE_FILE_SHA256[name]
    }
    if hash_mismatches:
        raise DatasetValidationError(
            "Dataset files do not match the original Twiggy Genie v1 hashes",
            {"mismatches": hash_mismatches},
        )

    archive_info = _verify_archive(dataset_dir, archive_path, errors)
    if require_archive_signature and not archive_info["checked"]:
        _append_error(errors, "archive", "archive verification required but archive not found")

    try:
        rest_json = parse_restaurants_json(dataset_dir)
        rest_csv = parse_restaurants_csv(dataset_dir)
        dish_json = parse_dishes_json(dataset_dir)
        dish_csv = parse_dishes_csv(dataset_dir)
        intents = parse_intents(dataset_dir)
    except DatasetValidationError as exc:
        if errors:
            exc.details = {"errors": errors, "details": exc.details}
        raise

    # JSON vs CSV field-by-field reconciliation.
    json_csv_mismatches: list[dict[str, Any]] = []
    if len(rest_json) != len(rest_csv):
        json_csv_mismatches.append({"file": "restaurants", "message": "row count differs", "json": len(rest_json), "csv": len(rest_csv)})
    else:
        for i, (jrow, crow) in enumerate(zip(rest_json, rest_csv)):
            if jrow != crow:
                diffs = {k: {"json": jrow.get(k), "csv": crow.get(k)} for k in set(jrow) | set(crow) if jrow.get(k) != crow.get(k)}
                json_csv_mismatches.append({"file": "restaurants", "row": i + 2, "id": jrow.get("id"), "diffs": diffs})
    if len(dish_json) != len(dish_csv):
        json_csv_mismatches.append({"file": "dishes", "message": "row count differs", "json": len(dish_json), "csv": len(dish_csv)})
    else:
        for i, (jrow, crow) in enumerate(zip(dish_json, dish_csv)):
            if jrow != crow:
                diffs = {k: {"json": jrow.get(k), "csv": crow.get(k)} for k in set(jrow) | set(crow) if jrow.get(k) != crow.get(k)}
                json_csv_mismatches.append({"file": "dishes", "row": i + 2, "id": jrow.get("id"), "diffs": diffs})
    for mismatch in json_csv_mismatches[:50]:
        _append_error(errors, f"reconcile:{mismatch['file']}", f"JSON/CSV mismatch: {mismatch}")

    validate_restaurants(rest_json, errors)
    restaurant_ids = {r["id"] for r in rest_json}
    validate_dishes(dish_json, restaurant_ids, errors, warnings)
    validate_intents(intents, errors)

    counts = {"restaurants": len(rest_json), "dishes": len(dish_json), "intents": len(intents)}
    for key, expected in EXPECTED_COUNTS.items():
        if counts[key] != expected:
            _append_error(errors, f"count:{key}", f"expected {expected}, found {counts[key]}")

    flagged = []
    for row in rest_json:
        _safe, was_flagged = sanitize_description(row["description"], row["city"], row["cuisine"])
        if was_flagged:
            flagged.append(row["id"])

    if errors:
        raise DatasetValidationError(
            "Dataset validation failed; import refused",
            {"errors": errors[:100], "error_count": len(errors), "warnings": warnings},
        )

    manifest_payload = json.dumps(file_hashes, sort_keys=True, separators=(",", ":")).encode("utf-8")
    dataset_sha256 = sha256_bytes(manifest_payload)
    report = {
        "dataset_version": DATASET_VERSION,
        "dataset_sha256": dataset_sha256,
        "file_hashes": file_hashes,
        "archive": archive_info,
        "counts": counts,
        "json_csv_mismatches": 0,
        "restaurants_per_city": _counts(rest_json, "city"),
        "restaurants_per_cuisine": _counts(rest_json, "cuisine"),
        "closed_restaurants": sorted(r["id"] for r in rest_json if not r["is_open"]),
        "dishes_per_veg_type": _counts(dish_json, "veg_type"),
        "jain_friendly_dishes": sum(1 for d in dish_json if d["jain_friendly"]),
        "price_band_distribution": {str(k): v for k, v in sorted(_counts(rest_json, "price_band").items())},
        "allergen_counts": _allergen_counts(dish_json),
        "flagged_description_ids": flagged,
        "flagged_description_count": len(flagged),
        "warnings": warnings,
        "errors": [],
    }
    return DatasetBundle(restaurants=rest_json, dishes=dish_json, intents=intents, report=report)


def _counts(rows: list[dict[str, Any]], key: str) -> dict[Any, int]:
    counts: dict[Any, int] = {}
    for row in rows:
        counts[row[key]] = counts.get(row[key], 0) + 1
    return counts


def _allergen_counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        for allergen in row["allergens"]:
            counts[allergen] = counts.get(allergen, 0) + 1
    return dict(sorted(counts.items()))


def default_dataset_dir() -> Path:
    return settings.dataset_dir


def default_archive_path() -> Path:
    return settings.dataset_archive


def export_processed(bundle: DatasetBundle, processed_dir: Path | str | None = None) -> dict[str, str]:
    """Write normalized/processed artifacts and validation report."""
    processed_dir = Path(processed_dir) if processed_dir else settings.processed_dir
    processed_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, str] = {}

    # Validation report
    report_path = processed_dir / "validation_report.json"
    report_path.write_text(json.dumps(bundle.report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    written["validation_report"] = str(report_path)

    # Canonical normalized CSVs (raw descriptions included only in the audit copy?)
    # Public processed catalog keeps sanitized descriptions only.
    rest_path = processed_dir / "restaurants.normalized.csv"
    with rest_path.open("w", encoding="utf-8", newline="") as handle:
        cols = [
            "id", "name", "city", "cuisine", "description", "lat", "lng", "rating",
            "open_hours", "is_open", "price_band", "description_flagged",
        ]
        writer = csv.DictWriter(handle, fieldnames=cols)
        writer.writeheader()
        for row in bundle.restaurants:
            safe, flagged = sanitize_description(row["description"], row["city"], row["cuisine"])
            writer.writerow({**{k: row[k] for k in cols if k in row}, "description": safe, "description_flagged": str(flagged)})
    written["restaurants_normalized"] = str(rest_path)

    dish_path = processed_dir / "dishes.normalized.csv"
    with dish_path.open("w", encoding="utf-8", newline="") as handle:
        cols = [
            "id", "restaurant_id", "name", "veg_type", "jain_friendly", "spice_level",
            "allergens", "price", "prep_minutes", "rating",
        ]
        writer = csv.DictWriter(handle, fieldnames=cols)
        writer.writeheader()
        for row in bundle.dishes:
            writer.writerow({**row, "allergens": ";".join(row["allergens"])})
    written["dishes_normalized"] = str(dish_path)

    # Allergen join table (normalized) and intents preserved verbatim.
    allergen_path = processed_dir / "dish_allergens.normalized.csv"
    with allergen_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["dish_id", "allergen", "position"])
        writer.writeheader()
        for row in bundle.dishes:
            for position, allergen in enumerate(row["allergens"]):
                writer.writerow({"dish_id": row["id"], "allergen": allergen, "position": position})
    written["dish_allergens_normalized"] = str(allergen_path)

    intents_path = processed_dir / "intents.copy.json"
    intents_path.write_text(json.dumps(bundle.intents, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    written["intents_copy"] = str(intents_path)

    # SHA256SUMS for raw files, matching standard sha256sum format.
    lines = [f"{hash_hex}  twiggy_genie_v1/{name}" for name, hash_hex in bundle.report["file_hashes"].items()]
    sums_path = processed_dir / "SHA256SUMS"
    sums_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    written["sha256sums"] = str(sums_path)

    manifest = {
        "dataset_version": DATASET_VERSION,
        "dataset_sha256": bundle.dataset_sha256,
        "source_archive_sha256": ORIGINAL_ARCHIVE_SHA256,
        "source_url": "https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832421911-twiggy_genie_v1.zip",
        "counts": bundle.report["counts"],
        "processed_files": {k: Path(v).name for k, v in written.items()},
        "note": "Generated from the original archive only. No synthetic records.",
    }
    manifest_path = processed_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    written["manifest"] = str(manifest_path)
    return written


def load_intents_from_source(dataset_dir: Path | str | None = None) -> list[dict[str, Any]]:
    dataset_dir = Path(dataset_dir) if dataset_dir else settings.dataset_dir
    bundle = validate_dataset(dataset_dir)
    return bundle.intents
