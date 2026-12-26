"""Reads the hard facts out of a chat message with plain code (English and Hinglish).

Two uses:
* Limits the user states ("under 300", "in 30 minutes", "no peanuts") are pulled
  out here and forced into every search and preview, whatever the model does.
* The rules engine (rules.py) runs on these facts alone when no LLM is available.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

from .. import catalog

NUMBERS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "dozen": 12, "couple": 2, "double": 2,
    "ek": 1, "do": 2, "teen": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5, "che": 6,
    "saat": 7, "aath": 8, "nau": 9, "das": 10,
}
_NUM = r"(\d+|" + "|".join(sorted(NUMBERS, key=len, reverse=True)) + r")"

_YES = re.compile(
    r"^(yes|yeah|yep|yup|ya|sure|ok|okay|confirm(ed)?|correct|proceed|go ahead|do it|done|"
    r"place (it|the order|order)|order (it|now)|book it|sounds good|looks good|perfect|great|fine|"
    r"haan?|han ?ji|haan ?ji|ji|theek hai|thik hai|kar ?do|kardo|mangwa ?do|bilkul|chalega|"
    r"please|pls|thanks|thank you|place|order|it|and|do|that s|thats|all good|good|👍|✅|[\s,.!])+$", re.I)
_YES_CORE = re.compile(
    r"\b(yes|yeah|yep|yup|ya|sure|ok|okay|confirm(ed)?|proceed|go ahead|do it|place (it|the order|order)|"
    r"order (it|now)|book it|sounds good|looks good|perfect|great|fine|haan?|han ?ji|ji|theek hai|thik hai|"
    r"kar ?do|kardo|mangwa ?do|bilkul|chalega|all good)\b|👍|✅", re.I)
_NO = re.compile(r"^\W*(no|nope|nah|nahi|nahin|mat|don'?t|do not|stop|cancel|not now|leave it|rehne do)\b", re.I)

_ALLERGEN_WORDS = {
    "peanut": r"peanuts?|groundnuts?|moongphali|mungfali",
    "tree_nut": r"tree ?nuts?|cashews?|almonds?|kaju|badam|pista",
    "dairy": r"dairy|milk|lactose|doodh",
    "egg": r"eggs?|anda|ande",
    "gluten": r"gluten|wheat",
    "shellfish": r"shell ?fish|prawns?|shrimps?|crabs?|jhinga",
    "soy": r"soya?",
}
_AVOID = r"(?:no|without|allergic to|allergy to|allergy|avoid|bina|except|not? have|can'?t (?:eat|have))"

_CUISINES = {
    "South Indian": r"south[ -]?indian", "North Indian": r"north[ -]?indian",
    "Chinese": r"chinese|indo[ -]?chinese", "Street Food": r"street ?food|chaat", "Healthy": r"healthy|diet food",
    "Seafood": r"sea ?food", "Biryani": r"(?!)", "Desserts": r"desserts?|sweets?|sweet dish|meetha|mithai",
}
_VAGUE = {
    "something", "anything", "nice", "good", "tasty", "yummy", "food", "order", "eat", "hungry", "want", "need",
    "get", "me", "i", "am", "im", "m", "a", "an", "the", "some", "to", "for", "please", "pls", "can", "you", "u", "my",
    "kuch", "kuchh", "khana", "accha", "acha", "achha", "mangao", "mangwao", "mangwa", "do", "chahiye", "bhook",
    "lagi", "hai", "mujhe", "best", "surprise", "whatever", "now", "today", "hi", "hello", "hey", "genie",
    "feel", "like", "having", "eating", "would", "really", "just", "bring", "give", "send", "ho", "bhi", "it",
    "make", "whats", "what", "should", "is", "lunch", "dinner", "breakfast", "snack", "office", "home",
}
# Words that appear in dish names but say nothing about which dish is meant.
_WEAK_DISH_WORDS = {"special", "combo", "regular", "large", "veg", "bowl", "coastal", "sweet", "roll", "plate"}


@dataclass
class Limits:
    """What the user has asked for in this order, beyond the saved profile."""
    max_total: int | None = None
    max_eta_minutes: int | None = None
    exclude_allergens: list[str] = field(default_factory=list)
    veg_only: bool = False

    def merge(self, new: "Limits") -> None:
        """Later numbers replace earlier ones; things to avoid only add up."""
        self.max_total = new.max_total or self.max_total
        self.max_eta_minutes = new.max_eta_minutes or self.max_eta_minutes
        self.exclude_allergens = sorted({*self.exclude_allergens, *new.exclude_allergens})
        self.veg_only = self.veg_only or new.veg_only


@dataclass
class Facts:
    limits: Limits
    query: str = ""                 # dish words found in the message
    cuisine: str | None = None
    quantity: int | None = None
    min_spice: int | None = None
    max_spice: int | None = None
    restaurant_id: str | None = None
    unknown_restaurant: str | None = None
    vague: bool = False             # nothing concrete to act on


def is_yes(text: str) -> bool:
    """A clean yes and nothing else. "yes but make it two" is an edit, not a yes."""
    text = re.sub(r"[’']", " ", text.strip())
    return bool(_YES.match(text) and _YES_CORE.search(text))


def is_no(text: str) -> bool:
    return bool(_NO.match(text.strip()))


def to_int(word: str) -> int:
    return int(word) if word.isdigit() else NUMBERS[word.lower()]


def read_limits(text: str) -> Limits:
    t = text.lower().replace(",", "")
    out = Limits()
    money = (re.search(r"(?:under|below|less than|within|max(?:imum)?|upto|up to|budget(?: of| is)?|"
                       r"not more than)\s*(?:₹|rs\.?|inr)?\s*(\d{2,6})(?!\s*(?:min|hour|hr|km|\d))", t)
             or re.search(r"(?:₹|rs\.?)?\s*(\d{2,6})\s*(?:₹|rs\.?|rupees|rupaye|rupay)?\s*"
                          r"(?:se kam|ke andar|tak\b|or less|max\b)", t))
    if money:
        out.max_total = int(money.group(1))
    minutes = re.search(r"(\d{1,3})\s*-?\s*(?:min(?:ute)?s?|mins)\b", t)
    if minutes:
        out.max_eta_minutes = int(minutes.group(1))
    elif re.search(r"half an hour|half hour|aadhe ghante", t):
        out.max_eta_minutes = 30
    any_allergen = "|".join(_ALLERGEN_WORDS.values())
    # "without peanuts or soy": the whole run of allergen words after the "without"
    avoided = " ".join(re.findall(
        rf"\b{_AVOID}\s+((?:(?:any|added|or|and|nuts?|{any_allergen})\b[\s/&]*)+)", t))
    for allergen, words in _ALLERGEN_WORDS.items():
        if re.search(rf"\b(?:{words})\b", avoided) \
                or re.search(rf"\b(?:{words})[ -]?(?:free|allergy|mat|nahi|nahin)\b", t):
            out.exclude_allergens.append(allergen)
    if re.search(rf"\b{_AVOID}\s+(?:any\s+)?nuts?\b|\bnut[ -]?free\b", t):
        out.exclude_allergens += ["peanut", "tree_nut"]
    if re.search(r"\b(?:i'?m|i am|pure|only|strictly)\s+(?:a\s+)?veg(?:etarian|gie)?\b|\bvegetarian\b|\bshakahari\b", t) \
            and not re.search(r"\bnon[ -]?veg", t):
        out.veg_only = True
    out.exclude_allergens = sorted(set(out.exclude_allergens))
    return out


def _find_restaurant(text: str, city: str) -> tuple[str | None, str | None]:
    """(id, None) if a restaurant is named, (None, name) if the user names one we do not have."""
    t = text.lower()
    here = [r for r in catalog.RESTAURANTS.values() if r["city"] == city]
    by_id = re.search(r"\br\d{3}\b", t)
    if by_id and by_id.group().upper() in catalog.RESTAURANTS:
        return by_id.group().upper(), None
    for r in here:
        if r["name"].lower() in t:
            return r["id"], None
    named = re.search(r"\b(?:from|at)\s+((?:[a-z']+\s+){1,3}\d{1,3})\b", t)
    if named:
        close = difflib.get_close_matches(named.group(1), [r["name"].lower() for r in here], 1, 0.85)
        if close:
            return next(r["id"] for r in here if r["name"].lower() == close[0]), None
        return None, named.group(1).title()
    for r in here:      # "from Chaat Hub" without the branch number
        if re.search(rf"\b(?:from|at)\s+{re.escape(r['name'].lower().rsplit(' ', 1)[0])}\b", t):
            return r["id"], None
    return None, None


def read(text: str, city: str) -> Facts:
    t = text.lower()
    facts = Facts(limits=read_limits(text))
    facts.restaurant_id, facts.unknown_restaurant = _find_restaurant(text, city)

    if re.search(r"\b(less|not (?:too|so|very)|kam|no)\s+(spicy|spice|teekha|tikha|mirch)|\b(mild|light|halka)\b", t):
        facts.max_spice = 2
    elif re.search(r"\b(spicy|spicier|teekha|tikha|fiery|hot and spicy|masaledar)\b", t):
        facts.min_spice = 4
    facts.cuisine = next((c for c, rx in _CUISINES.items() if re.search(rf"\b(?:{rx})\b", t)), None)

    # Remove what has been understood, so "300" or "no peanuts" is not read as a dish or quantity.
    rest = re.sub(rf"\b{_AVOID}\s+[a-z]+(?:\s+(?:or|and)\s+[a-z]+)?", " ", t)
    rest = re.sub(r"(?:₹|rs\.?\s*)\d+|\d+\s*(?:₹|rs|rupees|min\w*|km|se kam|ke andar|tak)\b", " ", rest)
    rest = re.sub(r"\b(?:under|below|within|max|upto|up to|less than|budget(?: of)?)\s*\d+", " ", rest)
    rest = re.sub(r"\b(?:from|at)\s+(?:[a-z']+\s+){1,3}\d{1,3}\b", " ", rest)
    if facts.restaurant_id:
        rest = rest.replace(catalog.RESTAURANTS[facts.restaurant_id]["name"].lower(), " ")
    rest = re.sub(r"\b(?:i'?m|i am)\s+(?:a\s+)?(?:veg\w*|jain)\b", " ", rest)

    vocabulary, found = catalog.DISH_WORDS - _WEAK_DISH_WORDS, []
    for w in catalog.words_of(rest):
        if w in _VAGUE or w in found or w in NUMBERS:
            continue
        match = w if w in vocabulary else next(
            iter(difflib.get_close_matches(w, vocabulary, 1, 0.84)), None) if len(w) > 3 else None
        if match and match not in found:
            found.append(match)
    facts.query = " ".join(found)

    qty = (re.search(rf"\b(?:for|make it|make that|x)\s+{_NUM}\b(?!\s*(?:am|pm|o'?clock))", rest)
           or re.search(r"\b(\d{1,2})\b", rest)
           or re.search(rf"\b(?!do\b|a\b|an\b){_NUM}\s+(?=[a-z])", rest)
           or re.search(r"\b(do)\s+(?=" + "|".join(map(re.escape, found)) + r")", rest) if found
           else re.search(rf"\b(?:for|make it|make that)\s+{_NUM}\b", rest))
    if qty:
        facts.quantity = to_int(qty.group(1))

    leftover = [w for w in re.findall(r"[a-z]+", rest) if w not in _VAGUE and w not in NUMBERS]
    wants = (facts.query, facts.cuisine, facts.min_spice, facts.max_spice, facts.restaurant_id,
             facts.unknown_restaurant, facts.limits.max_total, facts.limits.exclude_allergens,
             facts.limits.veg_only, facts.limits.max_eta_minutes, re.search(r"\b(veg|jain|egg|usual|healthy)", t))
    facts.vague = not any(wants) and not leftover
    return facts
