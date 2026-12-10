"""Kontroll av att ett citat faktiskt finns i manifestet.

Det här är spärren mot påhittade löften: ett löfte publiceras bara om citatet
återfinns i PDF-texten (exakt efter normalisering, eller nästan exakt).
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from rapidfuzz import fuzz

THRESHOLD = 92.0  # partial_ratio; under detta räknas citatet som ej verifierat


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    text = text.replace("­", "")
    text = re.sub(r"[‘’‚‛′`´]", "'", text)
    text = re.sub(r"[“”„″«»]", '"', text)
    text = re.sub(r"[‐-―−]", "-", text)
    text = re.sub(r"(\w)-\s+(\w)", r"\1\2", text)      # kvarvarande avstavningar
    text = re.sub(r"[•▪●◦·]", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip(" .,;:")


@dataclass
class Match:
    verified: bool
    page: int | None
    score: float
    snippet: str | None = None  # närmaste textbit i manifestet (för nekade citat)


def bucket(score: float) -> str:
    """Grov klassning av ett nekat citat."""
    if score >= 85:
        return "nara"          # nästan ordagrant: kontrollen kan vara för hård
    if score >= 60:
        return "omformulerat"  # innehållet finns men orden är ändrade
    return "paahittat"         # hittas inte: troligen hallucinerat


ELLIPSIS = re.compile(r"\s*(?:\[\s*(?:\.\.\.|…)\s*\]|\(\s*(?:\.\.\.|…)\s*\))\s*")


LIST_LEAD = re.compile(r"^\s*[^.:\n]{0,60}:\s*(?:[•●▪◦\-–]\s*)?")


def split_parts(quote: str) -> list[str]:
    """Dela ett citat som modellen satt ihop med [...] i sina delar."""
    return [p.strip() for p in ELLIPSIS.split(quote) if len(normalize(p)) >= 12]


def locate_parts(quote: str, pages: list[str], hint: int | None = None) -> list[tuple[str, Match]]:
    """Kontrollera varje del för sig. Ett citat utan [...] ger en enda del."""
    parts = split_parts(quote) if ELLIPSIS.search(quote) else [quote]
    out = []
    for p in parts or [quote]:
        m = locate(p, pages, hint)
        if not m.verified:
            # Modellen sätter ibland listinledningen framför punkten ("Moderaterna vill: • Införa …").
            stripped = LIST_LEAD.sub("", p, count=1)
            if stripped != p and len(normalize(stripped)) >= 12:
                m2 = locate(stripped, pages, hint)
                if m2.verified:
                    p, m = stripped, m2
        out.append((p, m))
    return out


def locate(quote: str, pages: list[str], hint: int | None = None) -> Match:
    """Hitta citatet. Sidan som modellen angav (hint) och grannsidorna provas först."""
    q = normalize(quote)
    if len(q) < 12:
        return Match(False, hint, 0.0)
    norm_pages = [normalize(p) for p in pages]
    order = list(range(len(pages)))
    if hint and 1 <= hint <= len(pages):
        near = [hint - 1, hint - 2, hint]
        order = [i for i in near if 0 <= i < len(pages)] + [i for i in order if i not in near]

    best = Match(False, hint, 0.0)
    for i in order:
        if q in norm_pages[i]:
            return Match(True, i + 1, 100.0)
    best_i = None
    for i in order:
        score = fuzz.partial_ratio(q, norm_pages[i])
        if score > best.score:
            best, best_i = Match(score >= THRESHOLD, i + 1, score), i
    # Citat som sträcker sig över en sidbrytning
    if not best.verified:
        for i in range(len(pages) - 1):
            joined = norm_pages[i] + " " + norm_pages[i + 1]
            if q in joined:
                return Match(True, i + 1, 100.0)
        if best_i is not None:
            al = fuzz.partial_ratio_alignment(q, norm_pages[best_i])
            best.snippet = norm_pages[best_i][al.dest_start:al.dest_end][:500]
    return best
