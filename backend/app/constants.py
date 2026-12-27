"""Domain constants derived from the dataset README and application contract."""

from __future__ import annotations

SUPPORTED_CITIES: tuple[str, ...] = (
    "Bengaluru",
    "Mumbai",
    "Delhi",
    "Hyderabad",
    "Chennai",
    "Pune",
)

CITY_ALIASES: dict[str, str] = {
    "bengaluru": "Bengaluru",
    "bangalore": "Bengaluru",
    "banglore": "Bengaluru",
    "mumbai": "Mumbai",
    "bombay": "Mumbai",
    "delhi": "Delhi",
    "new delhi": "Delhi",
    "hyderabad": "Hyderabad",
    "secunderabad": "Hyderabad",
    "chennai": "Chennai",
    "madras": "Chennai",
    "pune": "Pune",
    "poona": "Pune",
}

# Geographic centres used only for default profile locations / distance estimates.
CITY_CENTRES: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}

SUPPORTED_CUISINES: tuple[str, ...] = (
    "South Indian",
    "Chinese",
    "Street Food",
    "Healthy",
    "North Indian",
    "Seafood",
    "Biryani",
    "Desserts",
)

DATASET_ALLERGENS: tuple[str, ...] = (
    "gluten",
    "tree_nut",
    "peanut",
    "soy",
    "dairy",
    "egg",
    "shellfish",
)

VEG_TYPES: tuple[str, ...] = ("veg", "egg", "nonveg")
DIETS: tuple[str, ...] = ("veg", "jain", "eggetarian", "nonveg")
DIET_ALIASES: dict[str, str] = {
    "veg": "veg",
    "vegetarian": "veg",
    "veg only": "veg",
    "pure veg": "veg",
    "jain": "jain",
    "jain food": "jain",
    "eggetarian": "eggetarian",
    "eggitarian": "eggetarian",
    "eggetarian ": "eggetarian",
    "ovo vegetarian": "eggetarian",
    "nonveg": "nonveg",
    "non-veg": "nonveg",
    "non veg": "nonveg",
    "nonvegetarian": "nonveg",
    "non-vegetarian": "nonveg",
    "non vegetarian": "nonveg",
    "meat": "nonveg",
    "anything": "nonveg",
}

DIET_RANK: dict[str, int] = {
    "jain": 3,
    "veg": 2,
    "eggetarian": 1,
    "nonveg": 0,
}

ORDER_STATUSES: tuple[str, ...] = (
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
)

CANCELLABLE_STATUSES: frozenset[str] = frozenset({"PLACED", "ACCEPTED", "PREPARING"})

ORDER_STATUS_LABELS: dict[str, str] = {
    "PLACED": "Order placed",
    "ACCEPTED": "Restaurant accepted",
    "PREPARING": "Kitchen is preparing",
    "OUT_FOR_DELIVERY": "Out for delivery",
    "DELIVERED": "Delivered",
    "CANCELLED": "Cancelled",
}

DEFAULT_EVAL_DIET = "nonveg"
DEFAULT_EVAL_CITY = "Bengaluru"

MAX_SEARCH_LIMIT = 25
DEFAULT_SEARCH_LIMIT = 8
