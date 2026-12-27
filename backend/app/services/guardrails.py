"""Code-enforced food safety guardrails.

All dietary and allergen decisions are made here, independently of any model.
Dataset allergen labels are authoritative; obvious dish-name matches provide a
second, conservative line of defence for custom allergens and missing labels.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from backend.app.constants import (
    CITY_ALIASES,
    CITY_CENTRES,
    DIET_ALIASES,
    DIETS,
    SUPPORTED_CITIES,
)
from backend.app.errors import AppError

# Phrases that map to one or more canonical dataset allergen labels.
_ALLERGEN_SYNONYMS: dict[str, tuple[str, ...]] = {
    "peanut": ("peanut",),
    "peanuts": ("peanut",),
    "groundnut": ("peanut",),
    "groundnuts": ("peanut",),
    "moongfali": ("peanut",),
    "mungfali": ("peanut",),
    "monkey nut": ("peanut",),
    "tree nut": ("tree_nut",),
    "tree nuts": ("tree_nut",),
    "tree_nut": ("tree_nut",),
    "treenut": ("tree_nut",),
    "treenuts": ("tree_nut",),
    "almond": ("tree_nut",),
    "almonds": ("tree_nut",),
    "cashew": ("tree_nut",),
    "cashews": ("tree_nut",),
    "walnut": ("tree_nut",),
    "walnuts": ("tree_nut",),
    "pistachio": ("tree_nut",),
    "pistachios": ("tree_nut",),
    "kaju": ("tree_nut",),
    "badam": ("tree_nut",),
    "nut": ("peanut", "tree_nut"),
    "nuts": ("peanut", "tree_nut"),
    "dairy": ("dairy",),
    "milk": ("dairy",),
    "milk products": ("dairy",),
    "lactose": ("dairy",),
    "cheese": ("dairy",),
    "butter": ("dairy",),
    "paneer": ("dairy",),
    "curd": ("dairy",),
    "yogurt": ("dairy",),
    "yoghurt": ("dairy",),
    "doodh": ("dairy",),
    "ghee": ("dairy",),
    "gluten": ("gluten",),
    "wheat": ("gluten",),
    "maida": ("gluten",),
    "atta": ("gluten",),
    "barley": ("gluten",),
    "rye": ("gluten",),
    "soy": ("soy",),
    "soya": ("soy",),
    "soybean": ("soy",),
    "soybeans": ("soy",),
    "soy sauce": ("soy",),
    "tofu": ("soy",),
    "egg": ("egg",),
    "eggs": ("egg",),
    "anda": ("egg",),
    "shellfish": ("shellfish",),
    "prawn": ("shellfish",),
    "prawns": ("shellfish",),
    "shrimp": ("shellfish",),
    "shrimps": ("shellfish",),
    "crab": ("shellfish",),
    "crabs": ("shellfish",),
    "lobster": ("shellfish",),
    "lobsters": ("shellfish",),
    "mollusc": ("shellfish",),
    "mollusks": ("shellfish",),
    "seafood": ("shellfish", "fish"),
}

# Conservative dish-name fallbacks. These are applied in addition to labels.
_ALLERGEN_NAME_PATTERNS: dict[str, re.Pattern[str]] = {
    "peanut": re.compile(r"\b(peanut|peanuts|groundnut|moongfali|mungfali)\b", re.I),
    "tree_nut": re.compile(
        r"\b(almond|almonds|cashew|cashews|walnut|walnuts|pistachio|pistachios|"
        r"hazelnut|hazelnuts|kaju|badam|tree\s*nuts?)\b",
        re.I,
    ),
    "dairy": re.compile(
        r"\b(paneer|butter|milk|cheese|curd|yogurt|yoghurt|malai|kulfi|ghee|doodh|lassi|rasmalai)\b",
        re.I,
    ),
    "gluten": re.compile(
        r"\b(wheat|naan|paratha|parathas|bhature|bread|pasta|noodles?|sooji|rava|semolina|burger)\b",
        re.I,
    ),
    "soy": re.compile(r"\b(soy|soya|soybean|soybeans|tofu|edamame)\b", re.I),
    "egg": re.compile(r"\b(egg|eggs|omelette|omelet|anda|mayonnaise)\b", re.I),
    "shellfish": re.compile(r"\b(prawn|prawns|shrimp|shrimps|crab|crabs|lobster|lobsters|shellfish)\b", re.I),
    "fish": re.compile(r"\b(fish|salmon|tuna|mackerel|sardine)\b", re.I),
}


def _split_allergen_terms(raw: str) -> list[str]:
    return [p.strip() for p in re.split(r"\s*(?:,|;|/|\band\b)\s*", raw, flags=re.I) if p.strip()]


def normalize_allergen(raw: str) -> set[str]:
    """Translate one allergen phrase into canonical/custom labels."""
    original = raw.strip().lower()
    if not original:
        return set()
    collapsed = re.sub(r"[\s_-]+", " ", original).strip()
    if collapsed in _ALLERGEN_SYNONYMS:
        return set(_ALLERGEN_SYNONYMS[collapsed])
    # Custom allergen label: safe token, no punctuation that could affect prompts.
    token = re.sub(r"[^a-z0-9]+", "_", collapsed).strip("_")
    if not token or len(token) > 40:
        raise AppError("INVALID_PROFILE", f"Unsupported allergen value: {raw!r}")
    return {token}


def normalize_allergens(values: Iterable[Any] | None, *, error_code: str = "INVALID_PROFILE") -> list[str]:
    """Normalize a list of allergen phrases into a stable, sorted canonical list."""
    if values is None:
        return []
    if isinstance(values, str):
        values = [values]
    try:
        iterator = list(values)
    except TypeError as exc:
        raise AppError(error_code, "Allergens must be a list of strings") from exc
    result: set[str] = set()
    for item in iterator:
        if not isinstance(item, str):
            raise AppError(error_code, "Each allergen must be a string")
        if len(item) > 120:
            raise AppError(error_code, "Allergen entry is too long")
        try:
            for part in _split_allergen_terms(item):
                result |= normalize_allergen(part)
        except AppError as exc:
            raise AppError(error_code, exc.message) from exc
    return sorted(result)


def normalize_diet(raw: Any, *, error_code: str = "INVALID_PROFILE") -> str:
    if not isinstance(raw, str):
        raise AppError(error_code, "Diet must be one of veg, jain, eggetarian or nonveg")
    key = re.sub(r"[\s_-]+", " ", raw.strip().lower())
    diet = DIET_ALIASES.get(key)
    if diet not in DIETS:
        raise AppError(
            error_code,
            f"Unsupported diet {raw!r}. Use veg, jain, eggetarian or nonveg.",
        )
    return diet


def normalize_city(raw: Any, *, error_code: str = "INVALID_PROFILE") -> str:
    if not isinstance(raw, str):
        raise AppError(error_code, "City must be one of " + ", ".join(SUPPORTED_CITIES))
    key = re.sub(r"\s+", " ", raw.strip().lower())
    city = CITY_ALIASES.get(key)
    if city not in SUPPORTED_CITIES:
        raise AppError(error_code, f"Unsupported city {raw!r}. Use one of {', '.join(SUPPORTED_CITIES)}.")
    return city


def city_centre(city: str) -> tuple[float, float]:
    return CITY_CENTRES[city]


def diet_allows(diet: str, dish: Any) -> bool:
    """Whether a dish's own attributes satisfy a diet."""
    veg_type = getattr(dish, "veg_type", None)
    jain = bool(getattr(dish, "jain_friendly", False))
    if diet == "nonveg":
        return veg_type in {"veg", "egg", "nonveg"}
    if diet == "eggetarian":
        return veg_type in {"veg", "egg"}
    if diet == "veg":
        return veg_type == "veg"
    if diet == "jain":
        return veg_type == "veg" and jain
    return False


def _allergen_in_dish(allergen: str, dish: Any) -> bool:
    labels = {a.lower() for a in getattr(dish, "allergens", [])}
    if allergen in labels:
        return True
    if allergen == "egg" and getattr(dish, "veg_type", None) == "egg":
        return True
    name = getattr(dish, "name", "") or ""
    pattern = _ALLERGEN_NAME_PATTERNS.get(allergen)
    if pattern is not None:
        return bool(pattern.search(name))
    # Custom allergen fallback: match the allergen phrase (or its underscore form).
    phrase = allergen.replace("_", " ")
    if not phrase:
        return False
    return bool(re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", name, re.I))


def dish_blockers(
    dish: Any,
    *,
    user_diet: str,
    user_allergens: Iterable[str],
    extra_allergens: Iterable[str] = (),
    extra_diet: str | None = None,
) -> list[dict[str, str]]:
    """Return every reason this dish may not be served to the user."""
    reasons: list[dict[str, str]] = []
    if not diet_allows(user_diet, dish):
        reasons.append(
            {
                "code": "DIET_VIOLATION",
                "message": f"{dish.name} does not match the {user_diet} diet.",
            }
        )
    if extra_diet and extra_diet != user_diet and not diet_allows(extra_diet, dish):
        reasons.append(
            {
                "code": "DIET_VIOLATION",
                "message": f"{dish.name} does not match the requested {extra_diet} diet.",
            }
        )
    allergens = set(user_allergens) | set(extra_allergens)
    for allergen in sorted(allergens):
        if _allergen_in_dish(allergen, dish):
            reasons.append(
                {
                    "code": "ALLERGEN_VIOLATION",
                    "message": f"{dish.name} conflicts with the {allergen} exclusion.",
                }
            )
    return reasons


def assert_dish_safe(
    dish: Any,
    *,
    user_diet: str,
    user_allergens: Iterable[str],
    extra_allergens: Iterable[str] = (),
    extra_diet: str | None = None,
    context: str = "cart",
) -> None:
    reasons = dish_blockers(
        dish,
        user_diet=user_diet,
        user_allergens=user_allergens,
        extra_allergens=extra_allergens,
        extra_diet=extra_diet,
    )
    if not reasons:
        return
    code = reasons[0]["code"]
    raise AppError(
        code,
        f"{dish.name} ({dish.id}) is blocked for this profile and cannot be added to the {context}.",
        details={
            "dish_id": dish.id,
            "dish_name": dish.name,
            "profile_diet": user_diet,
            "profile_allergens": sorted(set(user_allergens)),
            "extra_allergens": sorted(set(extra_allergens)),
            "reasons": reasons,
        },
    )


def sanitize_text(value: Any, max_length: int = 240) -> str:
    """Collapse whitespace from untrusted display text."""
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", value).strip()[:max_length]
