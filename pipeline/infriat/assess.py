"""Bedömning av om ett löfte har infriats."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from pydantic import ValidationError

from . import prompts, riksdagen
from .llm import LLMResult, Provider
from .schemas import Assessment, SourceRef, json_schema

TERMS = {2022: (date(2022, 9, 26), date(2026, 9, 13)), 2026: (date(2026, 9, 28), date(2030, 9, 8))}


@dataclass
class GovPeriod:
    name: str
    start: date
    end: date | None
    governing: list[str]
    support: list[str]


def mandate_text(abbr: str, periods: list[GovPeriod], term_start: date, term_end: date) -> tuple[str, str]:
    """Beskriv partiets roll under mandatperioden. Returnerar (text, starkaste roll)."""
    lines, roles = [], []
    for p in periods:
        end = p.end or date(2100, 1, 1)
        if end < term_start or p.start > term_end:
            continue
        role = "regeringsparti" if abbr in p.governing else "stödparti" if abbr in p.support else "opposition"
        roles.append(role)
        lines.append(f"- {p.name} ({p.start}–{p.end or 'pågår'}): {role}. Regering: {', '.join(p.governing)}"
                     + (f"; stödpartier: {', '.join(p.support)}" if p.support else ""))
    strongest = "regeringsparti" if "regeringsparti" in roles else "stödparti" if "stödparti" in roles else "opposition"
    return ("\n".join(lines) or "- okänt"), strongest


def next_role(abbr: str, periods: list[GovPeriod], term_end: date, today: date) -> str | None:
    """Partiets starkaste roll i regeringar som tillträtt efter valdagen (None om ingen ny regering finns än)."""
    later = [p for p in periods if p.start > term_end and p.start <= today]
    if not later:
        return None
    _, strongest = mandate_text(abbr, later, later[0].start, today)
    return strongest


def horizon_after(promise: dict, term_end: date) -> int | None:
    """Ett årtal efter periodens slut i löftet (t.ex. "till 2030"), annars None."""
    text = " ".join(str(promise.get(k) or "") for k in ("text", "quote", "conditions"))
    years = [int(y) for y in re.findall(r"\b(20[2-9]\d)\b", text) if int(y) > term_end.year]
    return max(years) if years else None


@dataclass
class AssessOutput:
    assessment: Assessment | None
    result: LLMResult | None
    error: str | None = None


def find_docs(provider: Provider, promise: dict, start: date, end: date, motions: bool):
    """Låt modellen föreslå sökfrågor i riksdagens språk (billigt, utan webbsökning), och sök med
    dem plus de automatiska nyckelorden. Partiets ord är ofta andra än lagtextens."""
    queries, usage = [riksdagen.keywords(promise["text"])], None
    try:
        res = provider.generate(system=prompts.QUERY_SYSTEM,
                                user=f"Löfte: {promise['text']}\nCitat: {promise['quote']}",
                                schema={"type": "object", "properties": {"queries": {"type": "array", "items": {"type": "string"}}},
                                        "required": ["queries"]}, search=False)
        queries += [q for q in (res.data or {}).get("queries", []) if isinstance(q, str)][:5]
        usage = res.usage
    except Exception:  # sökfrågorna är en hjälp, inte ett krav
        pass
    return riksdagen.search_many(queries, start, end, include_motions=motions), usage


def final_text(nxt: str | None, horizon: int | None, allow_pending: bool) -> str:
    role = {"regeringsparti": "regeringsparti", "stödparti": "stödparti", "opposition": "i opposition",
            None: "okänd (ingen ny regering har tillträtt)"}[nxt]
    return prompts.ASSESS_FINAL.format(
        next_role=role, horizon=f"Löftet har tidshorisonten {horizon}." if horizon else "Löftet har ingen tidshorisont efter perioden.",
        pending=prompts.FINAL_PENDING_OK if allow_pending else prompts.FINAL_NO_PENDING)


def assess_promise(provider: Provider, promise: dict, periods: list[GovPeriod], *, as_of: date,
                   search: bool = True, use_riksdagen: bool = True) -> AssessOutput:
    year = promise["election_year"]
    term_start, term_end = TERMS[year]
    end = min(term_end, as_of)
    final = as_of >= term_end  # slutbedömning: bokslut för perioden
    nxt = next_role(promise["party_abbr"], periods, term_end, date.today()) if final else None
    horizon = horizon_after(promise, term_end) if final else None
    # pagaende är bara rimligt i ett bokslut om löftet sträcker sig förbi perioden eller partiet sitter kvar vid makten
    allow_pending = bool(horizon) or nxt in ("regeringsparti", "stödparti")
    mandate, strongest = mandate_text(promise["party_abbr"], periods, term_start, end)
    docs, query_usage = (find_docs(provider, promise, term_start, end, strongest == "opposition")
                         if use_riksdagen else ([], None))
    user = prompts.ASSESS_USER.format(
        party_name=promise["party_name"], party_abbr=promise["party_abbr"], year=year, text=promise["text"],
        page=promise.get("page") or "?", quote=promise["quote"], specificity=promise.get("specificity") or "?", kind=promise.get("kind") or "okänd",
        final=final_text(nxt, horizon, allow_pending) if final else "", conditions=promise.get("conditions") or "inga angivna", term_start=term_start, term_end=term_end,
        mandate=mandate, as_of=as_of, riksdagen=riksdagen.format_docs(docs))
    try:
        res = provider.generate(system=prompts.ASSESS_SYSTEM, user=user, schema=json_schema(Assessment), search=search)
        a = Assessment.model_validate(res.data)
    except (ValidationError, ValueError) as e:
        return AssessOutput(None, None, str(e))
    # Regelkontroll: brutet är inte tillåtet för ett parti som bara suttit i opposition.
    if a.status == "brutet" and strongest == "opposition":
        a.status = "ej-infriat"
        a.explanation += " (Status justerad: partiet var i opposition under perioden.)"
    # Regelkontroll: i en slutbedömning finns inget pågående.
    if final and a.status == "pagaende" and not allow_pending:
        a.status = "ej-infriat"
        a.explanation += " (Status justerad: mandatperioden är slut, inget slutligt beslut fattades.)"
    # Slå ihop modellens egna källor med leverantörens sökcitat
    urls = {s.url for s in a.sources}
    for c in res.citations:
        if c["url"] not in urls:
            a.sources.append(SourceRef(url=c["url"], title=c.get("title")))
            urls.add(c["url"])
    if query_usage is not None:
        res.usage.add(query_usage)
    return AssessOutput(a, res)


def source_kind(url: str) -> str:
    u = url.lower()
    if "riksdagen.se" in u:
        return "riksdagen"
    if "regeringen.se" in u:
        return "regeringen"
    if any(d in u for d in (".gov.se", "myndighet", "skolverket.se", "polisen.se", "socialstyrelsen.se")):
        return "myndighet"
    if any(d in u for d in ("svt.se", "dn.se", "svd.se", "sverigesradio.se", "expressen.se", "aftonbladet.se", "gp.se", "tt.se")):
        return "nyhet"
    return "ovrigt"
