"""Deterministic natural-language understanding for the Genie agent.

This module only extracts *intent hints* (dish words, caps, quantities, etc.)
from a user message. It never decides prices, safety, availability or order
placement; every such decision is made by backend tools using database rows and
the authenticated profile. Optionally an LLM can suggest extra hints (see
agent.llm), but the rule-based parser always runs and merges conservatively.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from backend.app.config import settings
from backend.app.constants import DIET_RANK

NUMBER_WORDS: dict[str, int] = {
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "fifteen": 15,
    "twenty": 20,
}

# Allergen detection uses exclusion context so dish names like "egg fried rice"
# are not mistaken for an allergy statement.
ALLERGEN_SYNONYMS: dict[str, str] = {
    "peanut": r"(?:peanuts?|ground\s*nuts?|moongfali|mungfali)",
    "tree_nut": r"(?:tree\s*nuts?|almonds?|cashews?|walnuts?|pistachios?|kaju|badam)",
    "dairy": r"(?:dairy|milk(?:\s+products?)?|cheese|curd|yogurt|yoghurt|ghee|butter|doodh)",
    "gluten": r"(?:gluten|wheat|maida)",
    "soy": r"(?:soy|soya|soybean|soy\s+sauce|tofu)",
    "egg": r"(?:eggs?|anda)",
    "shellfish": r"(?:shellfish|prawns?|shrimps?|crabs?|lobsters?|molluscs?)",
}

CUISINE_PATTERNS: tuple[tuple[str, str], ...] = (
    ("Chinese", r"\bchinese\b|\bmanchurian\b|\bhakka\b|\bschezwan\b|\bkung\s+pao\b"),
    ("Desserts", r"\bdesserts?\b|\bsweets?\b|\bmithai\b"),
    ("South Indian", r"\bsouth\s+indian\b"),
    ("North Indian", r"\bnorth\s+indian\b"),
    ("Street Food", r"\bstreet\s+food\b"),
    ("Healthy", r"\bhealthy\b"),
    ("Seafood", r"\bseafood\b"),
)

STOPWORDS: frozenset[str] = frozenset(
    """
    a an the and or but if then so for with without to of from at in on under
    below within less than max maximum minimum budget price total spend upto
    arrives arrive arriving delivered delivery eta min mins minute minutes
    time fast quick quickly soon office people person persons guests guest
    lunch dinner breakfast brunch snack snacks meal meals food dish dishes eat
    eating hungry craving light heavy spicy mild hot something anything nice
    good great tasty delicious best top rated recommend recommends recommended
    recommendation recommendations whatever they them their you your we us
    let lets can could should would will may might do does did have has had
    order orders ordering get gets getting me my i want wanted like please
    show find look see serve serves serving menu today tonight now here there
    out also too plus only pure veg vegetarian vegan jain nonveg non egg
    eggetarian chinese indian south north street healthy seafood desserts
    dessert sweet sweets free allergic allergy avoid avoiding excluding skip
    no not without and x rupees rs inr one two three four five six seven eight
    nine ten option options choice choose pick take add adding put try trying
    what which who where when why how is are was were be been being it its this
    that these those uh um hey hello hi thanks thank ok okay yes confirm
    something anything else another more new fresh homemade style
    am im m s t re ve ll d allergic allergy
    """.split()
)

GREETING_RE = re.compile(
    r"^\s*(?:hi|hello|hey|namaste|hola|yo|good\s+(?:morning|afternoon|evening))\b[\s!,.?]*$",
    re.I,
)
HELP_RE = re.compile(
    r"^\s*(?:help|what\s+can\s+you\s+do|how\s+do\s+you\s+work|what\s+do\s+you\s+offer|commands|who\s+are\s+you)\b[\s!,.?]*$",
    re.I,
)
THANKS_RE = re.compile(r"^\s*(?:thanks|thank\s+you|thx|ty|great|awesome|perfect|nice|cool)\b[\s!,.?]*$", re.I)

AFFIRM_RE = re.compile(
    r"^\s*(?:"
    r"yes|yeah|yep|yup|ya|sure|ok|okay|k|alright|right|"
    r"confirm(?:\s+(?:it|this|that|order|the\s+order|high\s*value|placement))?|confirmed|"
    r"place\s+(?:it|the\s+order|my\s+order|this\s+order|that\s+order)|order\s+it|"
    r"go\s+ahead|do\s+it|proceed|sounds\s+good|accept(?:\s+option\s+\d+)?|book\s+it|"
    r"i\s+confirm(?:\s+(?:it|the\s+order|this\s+order|high\s*value))?|"
    r"please\s+(?:place|confirm|proceed|do\s+it|go\s+ahead)[\w\s]*|"
    r"yes[,!.\s].*|yeah[,!.\s].*|confirm[,!.\s].*|sure[,!.\s].*|ok(?:ay)?[,!.\s].*"
    r")\s*[.!]*\s*$",
    re.I,
)
DENY_RE = re.compile(
    r"^\s*(?:no|nope|nah|not\s+now|not\s+yet|don'?t|do\s+not|stop|abort|never\s*mind|nevermind|"
    r"cancel(?:\s+(?:it|that|this|the\s+order|my\s+order|checkout|the\s+checkout))?|"
    r"i\s+don'?t\s+want(?:\s+(?:it|that|to\s+order|this))?|"
    r"change\s+my\s+mind|reject|decline)\b[\s!.,]*$",
    re.I,
)
DENY_PHRASE_RE = re.compile(
    r"\b(?:don'?t\s+place|do\s+not\s+place|don'?t\s+order|do\s+not\s+order|never\s+mind|"
    r"no\s+thanks|not\s+now|nope|stop\s+the\s+order|cancel\s+(?:this|that|it|the\s+order|my\s+order))\b",
    re.I,
)

TRACK_RE = re.compile(
    r"\b(?:track(?:\s+(?:my\s+|the\s+)?order)?|where(?:'s|\s+is)\s+my\s+order|"
    r"order\s+(?:status|tracking)|status\s+of\s+(?:my\s+|the\s+)?order|tracking)\b",
    re.I,
)
ORDER_ID_RE = re.compile(r"\bTW-[A-Za-z0-9-]{4,}\b")
DISH_ID_RE = re.compile(r"\bD\d{4}\b", re.I)

QUANTITY_CHANGE_RE = re.compile(
    r"\b(?:make|set|change|update)\s+(?:it|that|them|this|those|the\s+quantity|quantity|qty)\s+(?:to\s+)?"
    r"(one|two|three|four|five|six|seven|eight|nine|ten|twenty|\d{1,2})\b"
    r"|\b(?:change|set|update)\s+(?:the\s+)?(?:quantity|qty)\s+(?:to\s+)?(\d{1,2})\b",
    re.I,
)
QUANTITY_OF_RE = re.compile(
    r"^\s*(?:make\s+)?(one|two|three|four|five|six|\d{1,2})\s+of\s+(?:them|those|it|that|these)\b",
    re.I,
)

VIEW_CART_RE = re.compile(
    r"^\s*(?:cart|my\s+cart|basket)\s*[?.!]*\s*$|"
    r"\b(?:view|show(?:\s+me)?|see|check|open|what(?:'s|\s+is)?\s+in)\s+(?:my\s+|the\s+)?(?:cart|basket)\b",
    re.I,
)
CLEAR_CART_RE = re.compile(
    r"\b(?:clear|empty|reset|wipe|remove\s+(?:everything|all(?:\s+items)?)\s+from)\s+(?:my\s+|the\s+)?(?:cart|basket)\b",
    re.I,
)
PREVIEW_RE = re.compile(
    r"\b(?:preview(?:\s+(?:my\s+|the\s+)?order)?|review\s+(?:my\s+|the\s+)?order|"
    r"check\s?out|checkout|show\s+(?:me\s+)?(?:the\s+|my\s+)?(?:order\s+)?(?:preview|total|summary)|"
    r"order\s+preview)\b",
    re.I,
)
MENU_RE = re.compile(
    r"\b(?:menu|what\s+does\s+.+\s+serve|what(?:'s|\s+is)\s+on\s+the\s+menu|dishes\s+at)\b",
    re.I,
)

RESTAURANT_STOP_WORDS = (
    "whatever|please|they|them|their|which|that|for|with|and|but|menu|recommend\\w*|"
    "suggest\\w*|today|tonight|deliver\\w*|serve\\w*"
)
RESTAURANT_FROM_RE = re.compile(
    r"\b(?:from|at)\s+([A-Za-z0-9][A-Za-z0-9'&.\- ]{0,60}?)(?=\s*(?:[,.;!?]|$|\b(?:"
    + RESTAURANT_STOP_WORDS
    + r")\b))",
    re.I,
)
RESTAURANT_MENU_RE = re.compile(
    r"\b(?:menu\s+(?:of|for|at|from)|what\s+does|dishes\s+at)\s+([A-Za-z0-9][A-Za-z0-9'&.\- ]{0,60}?)(?=\s*(?:[,.;!?]|$|\bserve\w*\b|\bhave\b|\bplease\b))",
    re.I,
)

RECOMMEND_RE = re.compile(
    r"\b(?:recommend(?:s|ed|ation)?|whatever|chef'?s?\s+choice|surprise\s+me|"
    r"you\s+choose|dealer'?s?\s+choice|anything\s+good|up\s+to\s+you)\b",
    re.I,
)

EVAL_TOKEN_RE = re.compile(r"\b(?:eval|test|token)\b", re.I)


@dataclass
class ParsedMessage:
    kind: str = "food_request"
    raw: str = ""
    cleaned: str = ""
    # Selection / command payloads
    index: int | None = None
    quantity_change: int | None = None
    order_id: str | None = None
    dish_id: str | None = None
    # Food request hints
    dish_query: str | None = None
    cuisine: str | None = None
    restaurant_query: str | None = None
    quantity: int | None = None
    cap: float | None = None
    max_eta: float | None = None
    min_spice: int | None = None
    max_spice: int | None = None
    extra_diet: str | None = None
    extra_allergens: list[str] = field(default_factory=list)
    light: bool = False
    want_cheap: bool = False
    wants_recommendation: bool = False
    vague: bool = False
    explicit_order: bool = False
    llm_assisted: bool = False

    def food_signature(self) -> dict[str, Any]:
        return {
            "dish_query": self.dish_query,
            "cuisine": self.cuisine,
            "restaurant_query": self.restaurant_query,
            "quantity": self.quantity,
            "cap": self.cap,
            "max_eta": self.max_eta,
            "min_spice": self.min_spice,
            "max_spice": self.max_spice,
            "extra_diet": self.extra_diet,
            "extra_allergens": list(self.extra_allergens),
            "light": self.light,
            "want_cheap": self.want_cheap,
            "wants_recommendation": self.wants_recommendation,
        }


def _word_or_int_number(raw: str) -> int | None:
    token = raw.strip().lower()
    if token.isdigit():
        return int(token)
    return NUMBER_WORDS.get(token)


@lru_cache
def dish_lexicon() -> tuple[str, ...]:
    """Base dish names from the supplied catalog, longest first."""
    path = settings.dataset_dir / "dishes.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return ()
    names: set[str] = set()
    for item in data if isinstance(data, list) else []:
        name = str(item.get("name", ""))
        base = re.sub(r"\s*\([^)]*\)\s*$", "", name).strip().lower()
        base = re.sub(r"\s+", " ", base)
        if base and len(base) >= 3:
            names.add(base)
    return tuple(sorted(names, key=lambda n: (-len(n.split()), -len(n), n)))


@lru_cache
def _lexicon_patterns() -> tuple[tuple[str, re.Pattern[str]], ...]:
    patterns: list[tuple[str, re.Pattern[str]]] = []
    for name in dish_lexicon():
        parts = [re.escape(part) + r"(?:s|es)?" for part in name.split()]
        pattern = re.compile(r"(?<![a-z0-9])" + r"\s+".join(parts) + r"(?![a-z0-9])", re.I)
        patterns.append((name, pattern))
    return tuple(patterns)


def _remove(work: str, pattern: str) -> str:
    return re.sub(pattern, " ", work, flags=re.I)


def _extract_quantity(lower: str) -> int | None:
    m_for = re.search(
        r"\bfor\s+(two|three|four|five|six|seven|eight|nine|ten|twenty|\d{1,2})(?:\s+(?:people|persons|guests|of\s+us))?\b",
        lower,
    )
    m_lead = re.match(
        r"^\s*(?:order|get|add|i(?:'d| would)?\s+like|i\s+want|give\s+me|find(?:\s+me)?|show(?:\s+me)?|please)?"
        r"\s*(?:me\s+)?(\d{1,2}|a|an|one|two|three|four|five|six|seven|eight|nine|ten|fifteen|twenty)\s+(?=[a-z])",
        lower,
    )
    m_x = re.search(r"\b(\d{1,2})\s*(?:x|×)\s+(?=[a-z])", lower)
    for candidate in (m_lead, m_for, m_x):
        if candidate is not None:
            value = _word_or_int_number(candidate.group(1))
            if value is not None and 1 <= value <= 99:
                return value
    return None


def _extract_cap(lower: str) -> float | None:
    caps: list[float] = []
    price_pattern = re.compile(
        r"(?:under|below|less\s+than|within|max(?:imum)?(?:\s+(?:price|budget|total|spend))?|"
        r"budget(?:\s+of)?|upto|up\s+to|<=?|≤)\s*(?:₹|rs\.?|inr)?\s*(\d[\d,]*)",
        re.I,
    )
    for m in price_pattern.finditer(lower):
        tail = lower[m.end() : m.end() + 16]
        if re.match(r"\s*(?:min|mins|minutes|km|kilomet\w*|%|stars?|rating)\b", tail):
            continue
        value = float(m.group(1).replace(",", ""))
        if value > 0:
            caps.append(value)
    for m in re.finditer(r"(?:₹|rs\.?|inr)\s*(\d[\d,]*)", lower):
        value = float(m.group(1).replace(",", ""))
        if value > 0:
            caps.append(value)
    for m in re.finditer(r"\b(\d[\d,]*)\s*(?:rupees|rs\.?|inr)\b", lower):
        value = float(m.group(1).replace(",", ""))
        if value > 0:
            caps.append(value)
    return min(caps) if caps else None


def _extract_max_eta(lower: str) -> float | None:
    values: list[float] = []
    patterns = [
        r"\b(?:arrives?|arrive|delivered?|delivery|eta|within|in|under|less\s+than|by|takes?)\s+"
        r"(?:in\s+|within\s+|under\s+)?(\d{1,3})\s*(?:min|mins|minutes)\b",
        r"\b(\d{1,3})\s*(?:min|mins|minutes)\s*(?:or\s+less|max(?:imum)?|tops?)\b",
    ]
    for pattern in patterns:
        for m in re.finditer(pattern, lower):
            values.append(float(m.group(1)))
    return min(values) if values else None


def _price_phrases() -> list[str]:
    return [
        r"\b(?:under|below|less\s+than|within|max(?:imum)?(?:\s+(?:price|budget|total|spend))?|"
        r"budget(?:\s+of)?|upto|up\s+to|<=?|≤)\s*(?:₹|rs\.?|inr)?\s*\d[\d,]*(?!\s*(?:min|mins|minutes|km|%|stars?))\b",
        r"\b(?:₹|rs\.?|inr)\s*\d[\d,]*\b",
        r"\b\d[\d,]*\s*(?:rupees|rs\.?|inr)\b",
    ]


def _eta_phrases() -> list[str]:
    return [
        r"\b(?:that\s+|which\s+)?(?:arrives?|delivered?|delivery|eta)\s+(?:in\s+|within\s+|under\s+)?\d{1,3}\s*(?:min|mins|minutes)\b",
        r"\b(?:within|in|under|less\s+than|by)\s+\d{1,3}\s*(?:min|mins|minutes)\b",
        r"\b\d{1,3}\s*(?:min|mins|minutes)\s*(?:or\s+less|max(?:imum)?|tops?)\b",
    ]


def _extract_allergens(lower: str) -> list[str]:
    found: set[str] = set()
    if re.search(r"\b(?:no|without|avoid(?:ing)?)\s+nuts?\b|\bnut[\s-]*free\b", lower):
        found.update({"peanut", "tree_nut"})
    for canonical, syn in ALLERGEN_SYNONYMS.items():
        patterns = [
            rf"\b(?:no|without|avoid(?:ing)?|free\s+(?:of|from)|excluding|skip)\s+(?:any\s+)?{syn}\b",
            rf"\b{syn}[\s-]*free\b",
            rf"\ballerg(?:y|ic)\s+to\s+{syn}\b",
        ]
        if any(re.search(p, lower) for p in patterns):
            found.add(canonical)
    return sorted(found)


def _remove_allergen_phrases(work: str) -> str:
    if re.search(r"\b(?:no|without|avoid(?:ing)?)\s+nuts?\b|\bnut[\s-]*free\b", work, flags=re.I):
        work = re.sub(r"\b(?:no|without|avoid(?:ing)?)\s+nuts?\b|\bnut[\s-]*free\b", " ", work, flags=re.I)
    for syn in ALLERGEN_SYNONYMS.values():
        work = re.sub(
            rf"\b(?:no|without|avoid(?:ing)?|free\s+(?:of|from)|excluding|skip|allerg(?:y|ic)\s+to)\s+(?:any\s+)?{syn}\b",
            " ",
            work,
            flags=re.I,
        )
        work = re.sub(rf"\b{syn}[\s-]*(?:free|allergy)\b", " ", work, flags=re.I)
    return work


def _extract_diet(lower: str) -> str | None:
    diet: str | None = None
    if re.search(r"\bjain\b", lower):
        diet = "jain"
    if re.search(r"(?<!non[\s-])\b(?:vegetarian|pure\s+veg|veg\s+only|veg)\b", lower):
        if diet is None or DIET_RANK["veg"] > DIET_RANK[diet]:
            diet = "veg"
    if re.search(r"\b(?:eggetarian|eggitarian|eggetarian|ovo[\s-]?vegetarian)\b", lower):
        if diet is None or DIET_RANK["eggetarian"] > DIET_RANK[diet]:
            diet = "eggetarian"
    return diet


def _remove_diet_phrases(work: str) -> str:
    work = re.sub(r"\bi(?:'m| am)\s+(?:a\s+)?(?=vegetarian|vegan|jain|eggetarian)\b", " ", work, flags=re.I)
    work = re.sub(
        r"\b(?:pure\s+veg|veg\s+only|vegetarian|eggetarian|eggitarian|ovo[\s-]?vegetarian|vegan|jain(?:\s+food)?)\b",
        " ",
        work,
        flags=re.I,
    )
    work = re.sub(r"(?<!non[\s-])\bveg\b", " ", work, flags=re.I)
    return work


def _extract_restaurant(text: str, *, menu: bool = False) -> str | None:
    if menu:
        m = RESTAURANT_MENU_RE.search(text)
        if m:
            phrase = m.group(1).strip(" -'\"")
            if phrase and phrase.lower() not in {"the", "a", "my"}:
                return phrase[:80]
        return None
    m = RESTAURANT_FROM_RE.search(text)
    if not m:
        return None
    phrase = m.group(1).strip(" -'\"")
    if not phrase or "menu" in phrase.lower():
        return None
    lower = phrase.lower()
    if lower.startswith(("the ", "a ", "an ", "my ")):
        # "from the menu" is not a restaurant; "from the Dosa Junction" might be.
        stripped = re.sub(r"^(?:the|a|an|my)\s+", "", phrase, flags=re.I).strip()
        if not stripped:
            return None
        phrase = stripped
    return phrase[:80]


def _extract_dish_query(work: str) -> tuple[str | None, str]:
    for name, pattern in _lexicon_patterns():
        m = pattern.search(work)
        if m:
            remaining = work[: m.start()] + " " + work[m.end() :]
            return name, remaining
    tokens = re.findall(r"[a-z0-9]+", work.lower())
    content = [t for t in tokens if t not in STOPWORDS and len(t) > 1 and not t.isdigit()]
    if content:
        return " ".join(content[:4]), work
    return None, work


def parse_message(message: str) -> ParsedMessage:
    """Parse a user message into a command or food-request intent."""
    raw = message.strip()
    lower = re.sub(r"\s+", " ", raw.lower())
    parsed = ParsedMessage(raw=raw)

    if not lower:
        parsed.kind = "help"
        return parsed

    # ---- order reference commands -----------------------------------------
    order_id_match = ORDER_ID_RE.search(raw)
    dish_id_match = DISH_ID_RE.search(raw)
    if dish_id_match:
        parsed.dish_id = dish_id_match.group(0).upper()
    if order_id_match:
        parsed.order_id = order_id_match.group(0).upper()

    # ---- selection / affinity shortcuts ------------------------------------
    selection_patterns = [
        (r"^(?:option|choice)\s*#?\s*(\d{1,2})\s*[.!]*$", None),
        (r"^(?:number|no\.?|#)\s*(\d{1,2})\s*[.!]*$", None),
        (r"^(\d{1,2})\s*[.!)]?$", None),
        (r"^(?:the\s+)?(first|second|third|fourth|fifth)(?:\s+one|\s+option)?\s*[.!]*$", {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5}),
        (r"^(?:i'?ll\s+take|i\s+want|i\s+would\s+like|give\s+me|let'?s\s+go\s+with|choose|pick|select|take)\s+(?:option\s*)?(?:the\s+)?(\d{1,2}|first|second|third|fourth|fifth)(?:\s+one|\s+option)?\s*[.!]*$", {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5}),
    ]
    for pattern, words in selection_patterns:
        m = re.match(pattern, lower, flags=re.I)
        if m:
            token = m.group(1)
            value = words.get(token) if words else int(token)
            if value and 1 <= value <= 9:
                parsed.kind = "select"
                parsed.index = value
                return parsed

    # ---- quantity change ----------------------------------------------------
    qm = QUANTITY_CHANGE_RE.search(lower) or QUANTITY_OF_RE.search(lower)
    if qm:
        token = next((g for g in qm.groups() if g), None)
        value = _word_or_int_number(token or "")
        if value is not None:
            parsed.kind = "quantity_change"
            parsed.quantity_change = value
            return parsed

    # ---- cart / preview commands -------------------------------------------
    if CLEAR_CART_RE.search(lower):
        parsed.kind = "clear_cart"
        return parsed
    if VIEW_CART_RE.search(lower) and not TRACK_RE.search(lower):
        parsed.kind = "view_cart"
        return parsed

    # ---- cancel / track / preview / menu -----------------------------------
    cancel_word = re.search(r"\bcancel\b", lower)
    if cancel_word and not re.search(r"\b(?:cancel\s+that|cancel\s+it|cancel\s+this)\b", lower):
        if parsed.order_id or re.search(r"\bcancel\s+(?:my\s+|the\s+|that\s+)?order\b|\bcancel_order\b", lower):
            parsed.kind = "cancel_order"
            return parsed
    if order_id_match and re.search(r"\b(?:track|status|where)\b", lower):
        parsed.kind = "track"
        return parsed
    if TRACK_RE.search(lower):
        parsed.kind = "track"
        return parsed
    if MENU_RE.search(lower):
        parsed.kind = "menu"
        parsed.restaurant_query = parsed.restaurant_query or _extract_restaurant(raw, menu=True)
        return parsed
    if PREVIEW_RE.search(lower):
        parsed.kind = "preview"
        return parsed
    if re.search(r"\bcancel\b", lower) and not DENY_RE.match(lower) and parsed.order_id:
        parsed.kind = "cancel_order"
        return parsed

    # ---- social / short replies --------------------------------------------
    if GREETING_RE.match(raw) or THANKS_RE.match(raw):
        parsed.kind = "greeting"
        return parsed
    if HELP_RE.match(raw):
        parsed.kind = "help"
        return parsed

    # ---- negation / affirmation --------------------------------------------
    if DENY_RE.match(lower) or DENY_PHRASE_RE.search(lower):
        parsed.kind = "deny"
        return parsed
    if AFFIRM_RE.match(lower):
        parsed.kind = "affirm"
        return parsed

    # ---- food request extraction -------------------------------------------
    parsed.kind = "food_request"
    parsed.explicit_order = bool(
        re.search(r"\b(?:order|add|checkout|buy|deliver|get\s+me|bring\s+me)\b", lower)
    )
    parsed.quantity = _extract_quantity(lower)
    parsed.cap = _extract_cap(lower)
    parsed.max_eta = _extract_max_eta(lower)
    parsed.extra_allergens = _extract_allergens(lower)
    parsed.extra_diet = _extract_diet(lower)
    parsed.wants_recommendation = bool(RECOMMEND_RE.search(raw))
    parsed.want_cheap = bool(re.search(r"\b(?:cheap|cheapest|affordable|budget[-\s]?friendly|economical|lowest\s+price)\b", lower))
    parsed.light = bool(re.search(r"\blight\b", lower))
    if parsed.light and parsed.max_spice is None and not re.search(r"\b(?:not\s+spicy|mild)\b", lower):
        parsed.max_spice = 2

    # Spice
    if re.search(r"\b(?:mild|not\s+spicy|less\s+spicy|non[-\s]?spicy|no\s+spice)\b", lower):
        parsed.max_spice = 1
        parsed.min_spice = None
    else:
        if re.search(r"\b(?:very|extra|super|really)\s+spicy\b|\bhigh\s+spice\b", lower):
            parsed.min_spice = 4
        elif re.search(r"\bspic(?:y|ier)\b|\bhot\b", lower):
            # "Spicy" requests real heat: on the 0-5 dataset scale require at
            # least level 3 rather than a merely medium dish.
            parsed.min_spice = 3
    if parsed.min_spice is not None and parsed.max_spice is not None and parsed.min_spice > parsed.max_spice:
        parsed.max_spice = None

    # Restaurant mention
    parsed.restaurant_query = _extract_restaurant(raw)

    # Build a working copy with constraint phrases removed.
    work = lower
    work = re.sub(r"\bfor\s+(?:two|three|four|five|six|seven|eight|nine|ten|twenty|\d{1,2})(?:\s+(?:people|persons|guests|of\s+us))?\b", " ", work)
    work = re.sub(
        r"^\s*(?:please\s+)?(?:order|get(?:\s+me)?|add|i(?:'d| would)?\s+like|i\s+want|give\s+me|bring\s+me|find(?:\s+me)?|show(?:\s+me)?)\s+",
        " ",
        work,
    )
    work = re.sub(
        r"^\s*(?:please\s+)?(?:\d{1,2}|a|an|one|two|three|four|five|six|seven|eight|nine|ten|fifteen|twenty)\s+(?=[a-z])",
        " ",
        work,
    )
    work = re.sub(r"\b\d{1,2}\s*(?:x|×)\s+", " ", work)
    for pattern in _eta_phrases():
        work = _remove(work, pattern)
    for pattern in _price_phrases():
        work = _remove(work, pattern)
    work = _remove_allergen_phrases(work)
    work = _remove_diet_phrases(work)
    if parsed.restaurant_query:
        work = work.replace(parsed.restaurant_query.lower(), " ")
        # Also drop a leading "from"/"at" left behind.
    work = re.sub(r"\b(?:from|at)\b", " ", work)
    work = re.sub(
        r"\b(?:very|extra|super|really)\s+spicy\b|\bspic(?:y|ier)\b|\bhot\b|\bmild\b|\bnot\s+spicy\b|"
        r"\bless\s+spicy\b|\bnon[-\s]?spicy\b|\blight\b|\bcheap(?:est)?\b|\baffordable\b|\bbudget[-\s]?friendly\b|"
        r"\beconomical\b|\blowest\s+price\b",
        " ",
        work,
    )
    work = re.sub(
        r"\b(?:recommend(?:s|ed|ation)?|whatever|chef'?s?\s+choice|surprise\s+me|you\s+choose|dealer'?s?\s+choice|anything\s+good|up\s+to\s+you)\b",
        " ",
        work,
    )

    # Cuisine (based on working copy so removed constraints don't leak)
    for cuisine, pattern in CUISINE_PATTERNS:
        if re.search(pattern, work, flags=re.I):
            parsed.cuisine = cuisine
            work = _remove(work, pattern)
            break

    # Dish query
    dish_query, work = _extract_dish_query(work)
    parsed.dish_query = dish_query
    parsed.cleaned = re.sub(r"\s+", " ", work).strip()

    parsed.vague = not any(
        [
            parsed.dish_query,
            parsed.cuisine,
            parsed.restaurant_query,
            parsed.min_spice is not None,
            parsed.max_spice is not None,
            parsed.cap is not None,
            parsed.max_eta is not None,
            parsed.extra_diet,
            parsed.extra_allergens,
            parsed.want_cheap,
            parsed.wants_recommendation,
            parsed.dish_id,
        ]
    )
    return parsed


def _merge_llm_hints(parsed: ParsedMessage, hints: dict[str, Any] | None) -> ParsedMessage:
    """Conservatively fill *missing* hints from an optional LLM parser.

    Rule-based values are never overwritten. Only short scalar filters are
    accepted; the LLM cannot set prices, IDs, addresses, confirmations or
    safety flags. Backend tools still enforce everything.
    """
    if not isinstance(hints, dict):
        return parsed
    if parsed.kind != "food_request":
        return parsed
    used = False
    if parsed.dish_query is None and isinstance(hints.get("dish_query"), str):
        value = re.sub(r"[^a-zA-Z0-9 ]", " ", hints["dish_query"]).strip()[:60]
        if value and any(tok not in STOPWORDS for tok in value.lower().split()):
            parsed.dish_query = " ".join(value.lower().split()[:4])
            used = True
    if parsed.cuisine is None and isinstance(hints.get("cuisine"), str):
        from backend.app.constants import SUPPORTED_CUISINES

        match = next((c for c in SUPPORTED_CUISINES if c.lower() == hints["cuisine"].strip().lower()), None)
        if match:
            parsed.cuisine = match
            used = True
    if parsed.cap is None and isinstance(hints.get("max_price"), (int, float)) and not isinstance(hints.get("max_price"), bool):
        value = float(hints["max_price"])
        if 0 < value <= 1_000_000:
            parsed.cap = value
            used = True
    if parsed.max_eta is None and isinstance(hints.get("max_eta"), (int, float)) and not isinstance(hints.get("max_eta"), bool):
        value = float(hints["max_eta"])
        if 0 < value <= 600:
            parsed.max_eta = value
            used = True
    if parsed.quantity is None and isinstance(hints.get("quantity"), int) and not isinstance(hints.get("quantity"), bool):
        if 1 <= hints["quantity"] <= 20:
            parsed.quantity = hints["quantity"]
            used = True
    if parsed.min_spice is None and isinstance(hints.get("min_spice"), int) and not isinstance(hints.get("min_spice"), bool):
        if 0 <= hints["min_spice"] <= 5:
            parsed.min_spice = hints["min_spice"]
            used = True
    if isinstance(hints.get("diet"), str):
        from backend.app.services.guardrails import normalize_diet

        try:
            diet = normalize_diet(hints["diet"])
        except Exception:
            diet = None
        if diet and diet != "nonveg":
            if parsed.extra_diet is None or DIET_RANK[diet] > DIET_RANK[parsed.extra_diet]:
                if parsed.extra_diet != diet:
                    parsed.extra_diet = diet
                    used = True
    if isinstance(hints.get("allergens"), list):
        from backend.app.services.guardrails import normalize_allergens

        try:
            extra = normalize_allergens([a for a in hints["allergens"] if isinstance(a, str)])
        except Exception:
            extra = []
        merged = sorted(set(parsed.extra_allergens) | set(extra))
        if merged != parsed.extra_allergens:
            parsed.extra_allergens = merged
            used = True
    parsed.llm_assisted = used
    return parsed
