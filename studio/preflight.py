"""Pre-flight text gate & shared pronunciation glossary engine."""

import re
from typing import Iterable

INDIC_LANGS = {"te", "hi", "ta", "kn", "gu", "ml", "mr", "bn", "pa", "od"}
APPROVED_TECH_ACRONYMS = {
    "IRDAI",
    "ICU",
    "OPD",
    "TPA",
    "KYC",
    "PAN",
    "UIDAI",
    "APK",
    "OTP",
    "UPI",
    "PDF",
    "EMI",
    "CBI",
    "RBD",
    "MHA",
    "DOT",
}


def apply_glossary(text: str, glossary_entries: Iterable[dict]) -> str:
    """Apply saved pronunciation replacements (longest-match first)."""
    out = text
    sorted_entries = sorted(glossary_entries, key=lambda g: len(g["source_term"]), reverse=True)
    for entry in sorted_entries:
        src = entry["source_term"]
        rep = entry["spoken_replacement"]
        if not src:
            continue
        if src.isascii():
            pattern = re.compile(rf"(?<!\w){re.escape(src)}(?!\w)", re.IGNORECASE)
            out = pattern.sub(rep, out)
        else:
            out = out.replace(src, rep)
    return out


def scan_preflight(
    text: str,
    lang_key: str,
    glossary_entries: Iterable[dict] = (),
) -> list[dict]:
    """Inspect a chunk for pronunciation/cost hazards before TTS."""
    flags: list[dict] = []
    known_terms = {g["source_term"].upper() for g in glossary_entries}

    # 1. Raw digits / percentages
    digit_matches = re.findall(r"\d+(?:[.,]\d+)?%?", text)
    if digit_matches:
        flags.append(
            {
                "code": "RAW_DIGITS",
                "severity": "warn",
                "detail": f"Digits found ({', '.join(digit_matches[:4])}) — consider spoken words",
            }
        )

    # 2. Unapproved uppercase acronyms
    acronyms = set(re.findall(r"\b[A-Z]{2,6}\b", text))
    unknown_acronyms = sorted(a for a in acronyms if a not in APPROVED_TECH_ACRONYMS and a not in known_terms)
    if unknown_acronyms:
        flags.append(
            {
                "code": "ACRONYM",
                "severity": "info",
                "detail": f"Acronyms ({', '.join(unknown_acronyms[:4])}) — verify pronunciation",
            }
        )

    # 3. Romanized leak in Indic languages
    if lang_key in INDIC_LANGS:
        tokens = re.findall(r"[^\s.,!?;:\"'()\-—…]+", text)
        if tokens:
            ascii_tokens = sum(1 for t in tokens if t.isascii() and any(c.isalpha() for c in t))
            ratio = ascii_tokens / len(tokens)
            if ratio > 0.65:
                flags.append(
                    {
                        "code": "ROMANIZED_LEAK",
                        "severity": "error",
                        "detail": f"{int(ratio * 100)}% Latin text in {lang_key} chunk — convert to native script",
                    }
                )

    # 4. Very short chunk (clipping risk)
    if len(text.strip()) < 25:
        flags.append(
            {
                "code": "SHORT_CHUNK",
                "severity": "warn",
                "detail": f"Short chunk ({len(text.strip())} chars) — risk of clipped opening",
            }
        )

    return flags
