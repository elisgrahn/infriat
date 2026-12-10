"""Manifest → vallöften.

Textbitarna gås igenom i ordning. Modellen ser listan över löften som redan hittats och markerar
upprepningar med `same_as`, så att samma åtagande blir ett löfte med flera citat i stället för
flera löften. Sammansatta löften delas upp och länkas med `related_to`. Varje citat kontrolleras
mot PDF:en; overifierade citat nekas och redovisas.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from pydantic import ValidationError
from rapidfuzz import fuzz

from . import prompts
from .llm import Provider, Usage
from .manifest import chunk_pages
from .schemas import ExtractedPromise, ExtractionResult, json_schema
from .verify import bucket, locate_parts, normalize

DUPLICATE_THRESHOLD = 92.0  # säkerhetsnät för nästan identiska löften som modellen missat att slå ihop


@dataclass
class Quote:
    quote: str
    page: int | None


@dataclass
class FinalPromise:
    pid: str                      # P1, P2, … (internt id under körningen)
    promise: ExtractedPromise
    quotes: list[Quote]           # första = huvudcitat
    related: set[str] = field(default_factory=set)
    children: set[str] = field(default_factory=set)   # konkreta delar (preciseras_av)
    parents: set[str] = field(default_factory=set)
    upgraded: bool = False

    @property
    def is_umbrella(self) -> bool:
        return bool(self.children)

    @property
    def page(self) -> int | None:
        return self.quotes[0].page


@dataclass
class Rejected:
    promise: ExtractedPromise
    page: int | None
    score: float
    snippet: str | None


@dataclass
class ExtractionOutput:
    promises: list[FinalPromise] = field(default_factory=list)
    rejected: list[Rejected] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    errors: list[str] = field(default_factory=list)
    merged: int = 0               # upprepningar som blev extra citat
    proposed: int = 0

    def stats(self) -> dict:
        b = {"nara": 0, "omformulerat": 0, "paahittat": 0}
        for r in self.rejected:
            b[bucket(r.score)] += 1
        firsts = [normalize(p.quotes[0].quote) for p in self.promises]
        shared = sum(1 for q in firsts if firsts.count(q) > 1)
        kinds: dict[str, int] = {}
        spec: dict[int, int] = {}
        for p in self.promises:
            kinds[p.promise.kind] = kinds.get(p.promise.kind, 0) + 1
            spec[p.promise.specificity] = spec.get(p.promise.specificity, 0) + 1
        umbrellas = sum(1 for p in self.promises if p.is_umbrella)
        return {"foreslagna": self.proposed, "godkanda": len(self.promises), "sammanslagna": self.merged,
                "uppgraderade": sum(1 for p in self.promises if p.upgraded), "paraply": umbrellas,
                "konkreta": len(self.promises) - umbrellas,
                "med_villkor": sum(1 for p in self.promises if p.promise.conditions),
                "uppdelade": shared, "lankar": sum(len(p.related) for p in self.promises) // 2,
                "flera_citat": sum(1 for p in self.promises if len(p.quotes) > 1),
                "nekade": len(self.rejected), **b, "typer": kinds, "specificitet": dict(sorted(spec.items()))}

    @property
    def verification_rate(self) -> float:
        return 1 - len(self.rejected) / self.proposed if self.proposed else 0.0


def known_list(promises: list[FinalPromise]) -> str:
    if not promises:
        return "(inga än)"
    return "\n".join(f"{p.pid} [s.{p.page}] {p.promise.text}" for p in promises)


def extract_manifest(provider: Provider, pages: list[str], *, party_name: str, party_abbr: str,
                     year: int, max_words: int = 1200, log=print) -> ExtractionOutput:
    out = ExtractionOutput()
    by_id: dict[str, FinalPromise] = {}
    schema = json_schema(ExtractionResult)
    chunks = chunk_pages(pages, max_words=max_words)
    for n, chunk in enumerate(chunks, 1):
        user = prompts.EXTRACT_USER.format(
            party_name=party_name, party_abbr=party_abbr, year=year, first_page=chunk.first_page,
            last_page=chunk.last_page, known=known_list(out.promises), text=chunk.text)
        try:
            res = provider.generate(system=prompts.EXTRACT_SYSTEM, user=user, schema=schema)
            out.usage.add(res.usage)
            items = ExtractionResult.model_validate(res.data).promises
        except (ValidationError, ValueError) as e:
            out.errors.append(f"bit {n} (s. {chunk.first_page}–{chunk.last_page}): {e}")
            log(f"  ! bit {n}: {e}")
            continue
        out.proposed += len(items)
        local: dict[str, str] = {}          # n-ref → P-id inom denna bit
        pending: list[tuple[str, ExtractedPromise]] = []
        new_count = merged_count = 0
        for item in items:
            parts = locate_parts(item.quote, pages, hint=item.page)
            failed = [m for _, m in parts if not m.verified]
            if failed:
                worst = min(failed, key=lambda m: m.score)
                out.rejected.append(Rejected(item, worst.page, worst.score, worst.snippet))
                continue
            quotes = [Quote(q, m.page) for q, m in sorted(parts, key=lambda x: -len(x[0]))]
            target = by_id.get(item.same_as or "") or find_near_duplicate(item, out.promises)
            if target is not None:
                known = {normalize(q.quote) for q in target.quotes}
                new_quotes = [q for q in quotes if normalize(q.quote) not in known]
                if item.specificity > target.promise.specificity:
                    # Konkretare formulering av samma åtagande: uppgradera löftet och gör citatet till huvudcitat.
                    cond = item.conditions or target.promise.conditions
                    target.promise = item.model_copy(update={"conditions": cond})
                    target.quotes = new_quotes + target.quotes
                    target.upgraded = True
                else:
                    target.quotes += new_quotes
                    if item.conditions and not target.promise.conditions:
                        target.promise = target.promise.model_copy(update={"conditions": item.conditions})
                out.merged += 1
                merged_count += 1
                local[item.ref] = target.pid
                pending.append((target.pid, item))
                continue
            pid = f"P{len(out.promises) + 1}"
            fp = FinalPromise(pid, item, quotes)
            out.promises.append(fp)
            by_id[pid] = fp
            local[item.ref] = pid
            pending.append((pid, item))
            new_count += 1

        def resolve(ref: str | None) -> str | None:
            if not ref:
                return None
            return local.get(ref) or (ref if ref in by_id else None)

        for pid, item in pending:
            for r in item.related_to:
                other = resolve(r)
                if other and other != pid:
                    by_id[pid].related.add(other)
                    by_id[other].related.add(pid)
            parent = resolve(item.part_of)
            if parent and parent != pid:
                by_id[parent].children.add(pid)
                by_id[pid].parents.add(parent)
            for r in item.covers:
                child = resolve(r)
                if child and child != pid:
                    by_id[pid].children.add(child)
                    by_id[child].parents.add(pid)
        log(f"  bit {n}/{len(chunks)} s. {chunk.first_page}–{chunk.last_page}: {len(items)} förslag, "
            f"{new_count} nya, {merged_count} upprepningar")
    return out


def find_near_duplicate(item: ExtractedPromise, existing: list[FinalPromise]) -> FinalPromise | None:
    t = normalize(item.text)
    for p in existing:
        if fuzz.ratio(t, normalize(p.promise.text)) >= DUPLICATE_THRESHOLD:
            return p
    return None


def compare_to_reference(found: list[str], reference: list[str], threshold: float = 80.0) -> dict:
    """Ungefärlig täckning mot en referenslista (t.ex. v1:s löften eller facit)."""
    fn = [normalize(x) for x in found]
    hits = sum(1 for r in reference if any(fuzz.token_set_ratio(normalize(r), f) >= threshold for f in fn))
    return {"reference": len(reference), "found": len(found), "matched_reference": hits,
            "recall": round(hits / len(reference), 3) if reference else None}
