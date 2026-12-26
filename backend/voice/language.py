"""Hindi, English, and Hinglish language detection, number parsing, and alias normalization."""

from __future__ import annotations

import re
import unicodedata
from typing import Dict, List, Optional, Tuple

DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
# Single-codepoint precomposed Devanagari nukta chars -> base consonant
NUKTA_MAP = str.maketrans({
    "\u0958": "\u0915",  # क़ -> क
    "\u0959": "\u0916",  # ख़ -> ख
    "\u095a": "\u0917",  # ग़ -> ग
    "\u095b": "\u091c",  # ज़ -> ज
    "\u095c": "\u0921",  # ड़ -> ड
    "\u095d": "\u0922",  # ढ़ -> ढ
    "\u095e": "\u092b",  # फ़ -> फ
    "\u095f": "\u092f",  # य़ -> य
    "\u0931": "\u0930",  # ऱ -> र
    "\u0934": "\u0933",  # ऴ -> ळ
    "\u0929": "\u0928",  # ऩ -> न
})

# Distinctive Romanized Hindi (Hinglish) markers
HINGLISH_MARKERS = {
    "ne", "mein", "me", "karo", "kardo", "kar", "diya", "diye", "liya", "liye",
    "batao", "bataiye", "dikhao", "dikhaiye", "kitna", "kitni", "kitne",
    "bakaya", "baaki", "baki", "udhaar", "udhar", "khata", "khate", "hisaab", "hisab",
    "bikri", "munafa", "laabh", "labh", "kharcha", "kharch", "kharche", "rupaye", "rupye",
    "paise", "jod", "jodo", "joddo", "khatam", "kaun", "kaunsa", "kaunsi", "kaunse",
    "aaj", "kal", "mahine", "mahina", "kul", "pura", "poora", "hai", "hain", "hua", "hui",
    "hue", "raha", "rahi", "bolo", "sunna", "band", "kholo", "jao", "wapas", "naya", "nayi",
    "cheeni", "chini", "chawal", "atta", "tel", "daal", "dal", "doodh", "dudh", "chai",
    "grahak", "maal", "aakhiri", "radd", "mera", "mere", "meri", "tera", "apna", "se",
    "ko", "ka", "ki", "ke", "par", "pe", "wala", "wali", "wale", "chahiye", "milega",
    "bhej", "bhejo", "nikalo", "saman", "saaman", "dukaan", "bill banao",
    "haan", "nahi", "nahin", "theek", "thik", "accha", "achha", "kya", "kaise", "kaisa",
    "kaisi", "kab", "kahan", "abhi", "phir", "batana", "dikhana", "likho", "badlo", "badal",
    "hatao", "daalo", "jodna", "karna", "karni", "kaam", "rakho", "sahi", "galat",
    "pehle", "baad", "sirf", "dobara", "zyada", "jyada", "sab", "kuch", "aur",
    "rehne", "rahne", "chhod", "bhai", "yaar", "dijiye", "dena", "lena", "rakh",
}

HINDI_NUMBER_WORDS: List[Tuple[str, float]] = [
    ("साढ़े चार हजार", 4500), ("साढ़े तीन हजार", 3500), ("ढाई हजार", 2500), ("डेढ़ हजार", 1500),
    ("पांच हजार", 5000), ("पाँच हजार", 5000), ("पांच हज़ार", 5000), ("चार हजार", 4000),
    ("तीन हजार", 3000), ("दो हजार", 2000), ("दो हज़ार", 2000), ("एक हजार", 1000),
    ("एक हज़ार", 1000), ("हजार", 1000), ("हज़ार", 1000),
    ("पांच सौ", 500), ("पाँच सौ", 500), ("चार सौ", 400), ("तीन सौ", 300),
    ("दो सौ", 200), ("डेढ़ सौ", 150), ("सौ", 100),
    ("पचास", 50), ("चालीस", 40), ("तीस", 30), ("पच्चीस", 25), ("बीस", 20),
    ("पंद्रह", 15), ("बारह", 12), ("ग्यारह", 11), ("दस", 10),
    ("नौ", 9), ("आठ", 8), ("सात", 7), ("छह", 6), ("छः", 6),
    ("पांच", 5), ("पाँच", 5), ("चार", 4), ("तीन", 3), ("दो", 2), ("एक", 1),
    ("डेढ़", 1.5), ("ढाई", 2.5), ("आधा", 0.5),
]

EN_NUMBER_WORDS: Dict[str, float] = {
    "half": 0.5, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "twenty five": 25,
    "thirty": 30, "forty": 40, "fifty": 50, "hundred": 100, "thousand": 1000,
    "two thousand": 2000, "three thousand": 3000, "five thousand": 5000,
}

# Maps Hindi/Hinglish nouns to English canonical terms for database entity matching
PRODUCT_ALIASES: Dict[str, List[str]] = {
    "sugar": ["चीनी", "शक्कर", "शुगर", "chini", "cheeni", "shakkar"],
    "rice": ["चावल", "बासमती", "राइस", "chawal", "chaval", "basmati"],
    "wheat atta": ["आटा", "गेहूं", "गेहूँ", "व्हीट", "gehu", "atta", "aata"],
    "sunflower oil": ["तेल", "ऑयल", "tel", "oil", "sunflower"],
    "toor dal": ["दाल", "तूर", "dal", "daal", "toor"],
    "assam tea": ["चाय", "चाय पत्ती", "chai", "tea"],
    "bath soap": ["साबुन", "सोप", "sabun", "soap"],
    "masala chai": ["मसाला", "masala"],
    "full cream milk": ["फुल क्रीम दूध", "दूध", "मिल्क", "doodh", "dudh", "milk"],
    "toned milk": ["टोन्ड दूध", "toned"],
    "buffalo milk": ["भैंस का दूध", "buffalo"],
    "fresh curd": ["दही", "dahi", "curd"],
    "malai paneer": ["पनीर", "paneer"],
    "desi cow ghee": ["घी", "ghee"],
    "buttermilk": ["छाछ", "लस्सी", "chaach", "buttermilk"],
    "biscuits": ["बिस्कुट", "biscuit", "biscuits", "biskut"],
    "salt": ["नमक", "namak", "salt"],
    "butter": ["मक्खन", "बटर", "makkhan", "butter"],
    "cheese": ["चीज़", "चीज", "cheese"],
    "detergent": ["डिटर्जेंट", "सर्फ", "surf", "detergent"],
    "shampoo": ["शैम्पू", "शैंपू", "shampoo"],
    "noodles": ["नूडल्स", "मैगी", "maggi", "noodles"],
    "turmeric": ["हल्दी", "haldi", "turmeric"],
    "chilli": ["मिर्च", "mirch", "chilli", "chili"],
}

CUSTOMER_ALIASES: Dict[str, List[str]] = {
    "ramesh": ["रमेश", "ramesh"],
    "sita": ["सीता", "sita", "seeta"],
    "sunita": ["सुनीता", "sunita"],
    "vikram": ["विक्रम", "vikram"],
    "meena": ["मीना", "meena", "mina"],
    "arvind": ["अरविंद", "अरविन्द", "arvind"],
    "kiran": ["किरण", "kiran"],
    "rahul": ["राहुल", "rahul"],
    "sharma": ["शर्मा", "sharma"],
    "kavita": ["कविता", "kavita"],
    "saffron": ["सैफ्रन", "saffron"],
}


def normalize_digits(text: str) -> str:
    return text.translate(DEVANAGARI_DIGITS)


def normalize_devanagari(text: str) -> str:
    """Normalize Devanagari digits and both precomposed/decomposed nukta chars."""
    decomposed = unicodedata.normalize("NFD", text)
    stripped = decomposed.replace("\u093c", "")
    recomposed = unicodedata.normalize("NFC", stripped)
    return recomposed.translate(NUKTA_MAP).translate(DEVANAGARI_DIGITS)


def detect_language(text: str, current_lang: Optional[str] = None) -> str:
    """Detect whether an utterance is Hindi ('hi'), Hinglish ('hinglish'), or English ('en').

    Maintains `current_lang` for short ambiguous replies like 'Credit', 'Yes', '1200', 'हाँ'.
    """
    raw = text.strip()
    if not raw:
        return current_lang or "en"

    if DEVANAGARI_RE.search(raw):
        return "hi"

    lower = raw.lower()
    tokens = re.findall(r"[a-z']+", lower)
    if not tokens:
        return current_lang or "en"

    # Avoid false positives on the common English pronoun "me" (e.g. "help me", "show me")
    hinglish_hits = sum(1 for tok in tokens if tok in HINGLISH_MARKERS and tok != "me")
    if hinglish_hits >= 1:
        return "hinglish"

    # Short numeric, currency/unit, or confirmation replies preserve active conversation language
    if len(tokens) <= 3 and current_lang in {"hi", "hinglish", "en"}:
        if any(w in lower for w in [
            "yes", "no", "ok", "okay", "cash", "credit", "upi", "card", "bank", "cancel",
            "confirm", "rupee", "rupees", "rs", "inr", "kg", "kgs", "bag", "bags", "pack",
            "packs", "packet", "packets", "box", "boxes", "litre", "liter", "unit", "units",
            "more", "please", "thanks", "nope", "sure", "done", "proceed",
        ]):
            return current_lang

    return "en"


def tts_locale_for(lang: str) -> str:
    """Map detected conversation language to the BCP-47 voice locale for synthesis."""
    if lang in {"hi", "hinglish"}:
        return "hi-IN"
    return "en-IN"


def parse_multilingual_number(text: str) -> Optional[float]:
    """Extract a numeric value from English, Hinglish, or Hindi (Devanagari words/digits)."""
    norm = normalize_devanagari(text).lower()

    # Prefer explicit numerals with optional commas/decimals
    m = re.search(r"(\d[\d,]*(?:\.\d+)?)", norm)
    if m:
        try:
            return float(m.group(1).replace(",", ""))
        except ValueError:
            pass

    # Check compound Hindi number words (longest match first)
    for phrase, val in HINDI_NUMBER_WORDS:
        if phrase in norm:
            return val

    # Check English number words
    for phrase, val in sorted(EN_NUMBER_WORDS.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{re.escape(phrase)}\b", norm):
            return val

    return None


def expand_aliases(text: str) -> str:
    """Append canonical English keywords for any Hindi/Hinglish product or customer aliases found."""
    norm = normalize_devanagari(text).lower()
    extras: List[str] = []
    for canonical, aliases in PRODUCT_ALIASES.items():
        if any(alias in norm for alias in aliases):
            extras.append(canonical)
    for canonical, aliases in CUSTOMER_ALIASES.items():
        if any(alias in norm for alias in aliases):
            extras.append(canonical)
    return f"{norm} {' '.join(extras)}".strip() if extras else norm


def localized(lang: str, *, en: str, hi: str, hinglish: Optional[str] = None) -> str:
    """Return a natural response string in English, Hindi (Devanagari), or Hinglish."""
    if lang == "hi":
        return hi
    if lang == "hinglish":
        return hinglish or hi
    return en
