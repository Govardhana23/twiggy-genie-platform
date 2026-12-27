"""User profile creation, normalization, serialization and change handling."""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import update
from sqlalchemy.orm import Session

from backend.app.constants import CITY_CENTRES, DEFAULT_EVAL_CITY, DEFAULT_EVAL_DIET
from backend.app.errors import AppError
from backend.app.models import Confirmation, User, UserAllergen
from backend.app.services.guardrails import normalize_allergens, normalize_city, normalize_diet
from backend.app.utils import iso, utcnow

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
SAFETY_FIELDS = {"diet", "allergens", "city", "address", "lat", "lng", "budget"}
PROFILE_FIELD_NAMES: tuple[str, ...] = (
    "name",
    "diet",
    "allergens",
    "city",
    "address",
    "lat",
    "lng",
    "budget",
)


def _default_address(city: str) -> str:
    return f"City centre, {city}"


def validate_email(raw: Any) -> str:
    if not isinstance(raw, str):
        raise AppError("INVALID_PROFILE", "A valid email address is required")
    email = raw.strip().lower()
    if not EMAIL_RE.match(email) or len(email) > 320:
        raise AppError("INVALID_PROFILE", "A valid email address is required")
    return email


def validate_budget(raw: Any) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise AppError("INVALID_PROFILE", "Budget must be a whole number of rupees")
    if raw < 1 or raw > 1_000_000:
        raise AppError("INVALID_PROFILE", "Budget must be between 1 and 1,000,000 rupees")
    return raw


def validate_coordinates(lat: Any, lng: Any) -> tuple[float, float]:
    if isinstance(lat, bool) or isinstance(lng, bool) or not isinstance(lat, (int, float)) or not isinstance(lng, (int, float)):
        raise AppError("INVALID_PROFILE", "Latitude and longitude must both be numbers")
    lat_f, lng_f = float(lat), float(lng)
    if not (-90 <= lat_f <= 90 and -180 <= lng_f <= 180):
        raise AppError("INVALID_PROFILE", "Latitude or longitude is out of range")
    return lat_f, lng_f


def _validate_name(raw: Any) -> str:
    if not isinstance(raw, str):
        raise AppError("INVALID_PROFILE", "Name must be text")
    name = re.sub(r"\s+", " ", raw.strip())[:120]
    return name or "Guest"


def _validate_address(raw: Any) -> str:
    if not isinstance(raw, str):
        raise AppError("INVALID_PROFILE", "Address must be text")
    address = re.sub(r"\s+", " ", raw.strip())[:500]
    if not address:
        raise AppError("INVALID_PROFILE", "Address cannot be empty")
    return address


def apply_profile_fields(
    db: Session,
    user: User,
    fields: dict[str, Any],
    *,
    allow_empty: bool = False,
) -> list[str]:
    """Validate and apply profile fields. Returns names of changed fields.

    Safety and delivery changes invalidate all active checkout confirmations.
    """
    changed: list[str] = []
    if not fields and not allow_empty:
        return changed

    if "city" in fields and fields["city"] is not None:
        new_city = normalize_city(fields["city"])
        if new_city != user.city:
            changed.append("city")

    old_default_address = _default_address(user.city)
    explicit_coords = "lat" in fields and "lng" in fields and fields["lat"] is not None and fields["lng"] is not None
    if explicit_coords:
        lat_f, lng_f = validate_coordinates(fields["lat"], fields["lng"])
        if lat_f != user.lat or lng_f != user.lng:
            changed.append("location")
        user.lat, user.lng = lat_f, lng_f
        user.location_is_explicit = True
    elif "lat" in fields or "lng" in fields:
        # Both or neither; half a coordinate is rejected instead of guessed.
        if fields.get("lat") is not None or fields.get("lng") is not None:
            raise AppError("INVALID_PROFILE", "Provide both lat and lng together")
    if "city" in changed:
        user.city = new_city
        if not explicit_coords:
            user.lat, user.lng = CITY_CENTRES[new_city]
            user.location_is_explicit = False
        if "address" not in fields:
            # Replace only the generated default address; preserve real addresses.
            if user.address in {old_default_address, ""}:
                user.address = _default_address(new_city)
    if "address" in fields and fields["address"] is not None:
        new_address = _validate_address(fields["address"])
        if new_address != user.address:
            changed.append("address")
        user.address = new_address

    if "name" in fields and fields["name"] is not None:
        new_name = _validate_name(fields["name"])
        if new_name != user.name:
            changed.append("name")
        user.name = new_name

    if "diet" in fields and fields["diet"] is not None:
        new_diet = normalize_diet(fields["diet"])
        if new_diet != user.diet:
            changed.append("diet")
        user.diet = new_diet

    if "allergens" in fields and fields["allergens"] is not None:
        if not isinstance(fields["allergens"], list):
            raise AppError("INVALID_PROFILE", "Allergens must be a list")
        normalized = normalize_allergens(fields["allergens"])
        if normalized != sorted(user.allergen_list):
            changed.append("allergens")
        # Mutate the loaded collection in place: replacing it wholesale can
        # insert new rows before deleting old ones for unchanged allergens.
        current = {row.allergen for row in user.allergens}
        wanted = set(normalized)
        for row in list(user.allergens):
            if row.allergen not in wanted:
                user.allergens.remove(row)
        for allergen in normalized:
            if allergen not in current:
                user.allergens.append(UserAllergen(allergen=allergen))

    if "budget" in fields:
        new_budget = validate_budget(fields["budget"])
        if new_budget != user.budget:
            changed.append("budget")
        user.budget = new_budget

    user.updated_at = utcnow()
    db.flush()

    if SAFETY_FIELDS.intersection(changed):
        invalidate_active_confirmations(db, user.id, reason="profile_changed")
    return changed


def invalidate_active_confirmations(db: Session, user_id: str, *, reason: str = "superseded") -> int:
    now = utcnow()
    result = db.execute(
        update(Confirmation)
        .where(
            Confirmation.user_id == user_id,
            Confirmation.used_at.is_(None),
            Confirmation.superseded_at.is_(None),
        )
        .values(superseded_at=now)
    )
    return int(result.rowcount or 0)


def build_profile_values(profile: dict[str, Any] | None) -> dict[str, Any]:
    """Validate an initial profile (signup / eval token) and return normalized values."""
    profile = dict(profile or {})
    city = normalize_city(profile["city"]) if profile.get("city") is not None else DEFAULT_EVAL_CITY
    diet = normalize_diet(profile["diet"]) if profile.get("diet") is not None else DEFAULT_EVAL_DIET
    if profile.get("allergens") is not None:
        if not isinstance(profile["allergens"], list):
            raise AppError("INVALID_PROFILE", "Allergens must be a list")
        allergens = normalize_allergens(profile["allergens"])
    else:
        allergens = []
    budget = validate_budget(profile.get("budget")) if "budget" in profile else None

    if profile.get("lat") is not None or profile.get("lng") is not None:
        if profile.get("lat") is None or profile.get("lng") is None:
            raise AppError("INVALID_PROFILE", "Provide both lat and lng together")
        lat, lng = validate_coordinates(profile["lat"], profile["lng"])
        explicit_location = True
    else:
        lat, lng = CITY_CENTRES[city]
        explicit_location = False

    name = _validate_name(profile["name"]) if profile.get("name") is not None else "Guest"
    address = _validate_address(profile["address"]) if profile.get("address") is not None else _default_address(city)

    return {
        "name": name,
        "diet": diet,
        "city": city,
        "address": address,
        "lat": lat,
        "lng": lng,
        "location_is_explicit": explicit_location,
        "budget": budget,
        "allergens": allergens,
    }


def create_user(
    db: Session,
    *,
    email: str,
    user_id: str,
    password_hash: str | None,
    profile: dict[str, Any],
    is_eval: bool = False,
) -> User:
    values = build_profile_values(profile)
    normalized_email = validate_email(email)
    user = User(
        id=user_id,
        email=normalized_email,
        password_hash=password_hash,
        name=values["name"],
        diet=values["diet"],
        city=values["city"],
        address=values["address"],
        lat=values["lat"],
        lng=values["lng"],
        location_is_explicit=values["location_is_explicit"],
        budget=values["budget"],
        is_eval=is_eval,
        allergens=[UserAllergen(allergen=a) for a in values["allergens"]],
    )
    db.add(user)
    db.flush()
    return user


def user_public(user: User) -> dict[str, Any]:
    return {
        "id": user.id,
        "email": user.email,
        "name": user.name,
        "diet": user.diet,
        "allergens": sorted(user.allergen_list),
        "city": user.city,
        "address": user.address,
        "lat": user.lat,
        "lng": user.lng,
        "budget": user.budget,
        "is_eval": bool(user.is_eval),
        "created_at": iso(user.created_at),
        "updated_at": iso(user.updated_at),
    }
