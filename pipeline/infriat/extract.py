"""Manifest → vallöften, med citatkontroll och dubblettrensning."""
from __future__ import annotations

from dataclasses import dataclass, field

from pydantic import ValidationError
from rapidfuzz import fuzz

from . import prompts
from .llm import Provider, Usage
from .manifest import chunk_pages
from .schemas import ExtractedPromise, ExtractionResult, json_schema
from .verify import bucket, locate, normalize

DUPLICATE_THRESHOLD = 90.0


@dataclass
class VerifiedPromise:
    promise: ExtractedPromise
    page: int | None
    verified: bool
    score: float
    snippet: str | None = None


@dataclass
class ExtractionOutput:
    promises: list[VerifiedPromise] = field(default_factory=list)
    rejected: list[VerifiedPromise] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    errors: list[str] = field(default_factory=list)

    duplicates: int = 0

    def rejection_stats(self) -> dict:
        b = {"nara": 0, "omformulerat": 0, "paahittat": 0}
        for r in self.rejected:
            b[bucket(r.score)] += 1
        return {"foreslagna": len(self.promises) + len(self.rejected) + self.duplicates,
                "godkanda": len(self.promises), "dubbletter": self.duplicates, "nekade": len(self.rejected), **b}

    @property
    def verification_rate(self) -> float:
        total = len(self.promises) + len(self.rejected)
        return len(self.promises) / total if total else 0.0


def extract_manifest(provider: Provider, pages: list[str], *, party_name: str, party_abbr: str,
                     year: int, max_words: int = 1200, log=print) -> ExtractionOutput:
    out = ExtractionOutput()
    schema = json_schema(ExtractionResult)
    chunks = chunk_pages(pages, max_words=max_words)
    for n, chunk in enumerate(chunks, 1):
        user = prompts.EXTRACT_USER.format(party_name=party_name, party_abbr=party_abbr, year=year,
                                           first_page=chunk.first_page, last_page=chunk.last_page, text=chunk.text)
        try:
            res = provider.generate(system=prompts.EXTRACT_SYSTEM, user=user, schema=schema)
            out.usage.add(res.usage)
            items = ExtractionResult.model_validate(res.data).promises
        except (ValidationError, ValueError) as e:
            out.errors.append(f"bit {n} (s. {chunk.first_page}–{chunk.last_page}): {e}")
            log(f"  ! bit {n}: {e}")
            continue
        for item in items:
            m = locate(item.quote, pages, hint=item.page)
            vp = VerifiedPromise(item, m.page, m.verified, m.score, m.snippet)
            (out.promises if m.verified else out.rejected).append(vp)
        log(f"  bit {n}/{len(chunks)} s. {chunk.first_page}–{chunk.last_page}: {len(items)} löften")
    before = len(out.promises)
    out.promises = dedupe(out.promises)
    out.duplicates = before - len(out.promises)
    return out


def dedupe(items: list[VerifiedPromise]) -> list[VerifiedPromise]:
    """Behåll den mest specifika varianten när två löften har nästan samma citat eller formulering."""
    kept: list[VerifiedPromise] = []
    for it in sorted(items, key=lambda x: -x.promise.specificity):
        q, t = normalize(it.promise.quote), normalize(it.promise.text)
        if any(fuzz.token_set_ratio(q, normalize(k.promise.quote)) >= DUPLICATE_THRESHOLD
               or fuzz.token_set_ratio(t, normalize(k.promise.text)) >= 95 for k in kept):
            continue
        kept.append(it)
    return sorted(kept, key=lambda x: (x.page or 0))


def compare_to_reference(found: list[str], reference: list[str], threshold: float = 80.0) -> dict:
    """Ungefärlig täckning mot en referenslista (t.ex. v1:s löften eller facit)."""
    fn = [normalize(x) for x in found]
    hits = sum(1 for r in reference if any(fuzz.token_set_ratio(normalize(r), f) >= threshold for f in fn))
    return {"reference": len(reference), "found": len(found), "matched_reference": hits,
            "recall": round(hits / len(reference), 3) if reference else None}
