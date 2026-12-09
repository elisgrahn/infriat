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
    for i in order:
        score = fuzz.partial_ratio(q, norm_pages[i])
        if score > best.score:
            best = Match(score >= THRESHOLD, i + 1, score)
    # Citat som sträcker sig över en sidbrytning
    if not best.verified:
        for i in range(len(pages) - 1):
            joined = norm_pages[i] + " " + norm_pages[i + 1]
            if q in joined:
                return Match(True, i + 1, 100.0)
    return best
