"""Bedömning av om ett löfte har infriats."""
from __future__ import annotations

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


@dataclass
class AssessOutput:
    assessment: Assessment | None
    result: LLMResult | None
    error: str | None = None


def assess_promise(provider: Provider, promise: dict, periods: list[GovPeriod], *, as_of: date,
                   search: bool = True, use_riksdagen: bool = True) -> AssessOutput:
    year = promise["election_year"]
    term_start, term_end = TERMS[year]
    end = min(term_end, as_of)
    final = as_of >= term_end  # slutbedömning: perioden är över, inget kan längre vara pågående
    mandate, strongest = mandate_text(promise["party_abbr"], periods, term_start, end)
    docs = riksdagen.search(riksdagen.keywords(promise["text"]), term_start, end,
                            include_motions=(strongest == "opposition")) if use_riksdagen else []
    user = prompts.ASSESS_USER.format(
        party_name=promise["party_name"], party_abbr=promise["party_abbr"], year=year, text=promise["text"],
        page=promise.get("page") or "?", quote=promise["quote"], specificity=promise.get("specificity") or "?", kind=promise.get("kind") or "okänd",
        final=prompts.ASSESS_FINAL if final else "", conditions=promise.get("conditions") or "inga angivna", term_start=term_start, term_end=term_end,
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
    if final and a.status == "pagaende":
        a.status = "ej-infriat"
        a.explanation += " (Status justerad: mandatperioden är slut, inget slutligt beslut fattades.)"
    # Slå ihop modellens egna källor med leverantörens sökcitat
    urls = {s.url for s in a.sources}
    for c in res.citations:
        if c["url"] not in urls:
            a.sources.append(SourceRef(url=c["url"], title=c.get("title")))
            urls.add(c["url"])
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
