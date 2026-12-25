"""Shared validation & PII-safe normalization helpers for WorkFlow Voice."""

from __future__ import annotations

import re

DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_PHONE_CLEAN_RE = re.compile(r"[\s\-().]+")


def normalize_phone(raw: str | None, *, allow_empty: bool = True) -> str:
    """Validate and normalize Indian and basic international phone numbers.

    Supports:
    - 10-digit Indian numbers (e.g. "9876543210", "98765 43210", "98765-43210")
    - +91 / 91 / leading 0 Indian formats (normalized to 10 digits)
    - Devanagari numerals (e.g. "९८७६५४३२१०")
    - Basic international numbers ("+<7..15 digits>")

    Never logs or includes the raw value in error messages.
    """
    if raw is None:
        if allow_empty:
            return ""
        raise ValueError("Phone number is required.")

    text = str(raw).translate(DEVANAGARI_DIGITS).strip()
    if not text:
        if allow_empty:
            return ""
        raise ValueError("Phone number is required.")

    cleaned = _PHONE_CLEAN_RE.sub("", text)
    if cleaned.startswith("+91") and len(cleaned) == 13 and cleaned[3:].isdigit():
        return cleaned[3:]
    if cleaned.startswith("91") and len(cleaned) == 12 and cleaned[2:].isdigit():
        return cleaned[2:]
    if cleaned.startswith("0") and len(cleaned) == 11 and cleaned[1:].isdigit():
        return cleaned[1:]
    if len(cleaned) == 10 and cleaned.isdigit():
        return cleaned
    if cleaned.startswith("+") and 8 <= len(cleaned) <= 16 and cleaned[1:].isdigit():
        return cleaned

    raise ValueError("Please provide a valid 10-digit Indian phone number (or +country code format).")


def extract_phone_from_text(text: str | None) -> str:
    """Extract and normalize a spoken phone number with spaces, hyphens, +91, or Devanagari digits."""
    if not text:
        return ""
    norm = str(text).translate(DEVANAGARI_DIGITS)
    candidates = re.findall(r"(?:\+91[\s\-]?)?\b0?[\d][\d\s\-]{8,16}\d\b", norm)
    for cand in candidates:
        try:
            return normalize_phone(cand, allow_empty=False)
        except ValueError:
            continue
    return ""


def redact_phone(value: str | None) -> str:
    """Return a non-PII marker for audit summaries and logs."""
    return "[redacted]" if (value and str(value).strip()) else ""
