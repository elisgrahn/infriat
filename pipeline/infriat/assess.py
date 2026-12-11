"""Bedömning av om ett löfte har infriats."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from pydantic import ValidationError

from . import prompts, riksdagen
from .llm import LLMResult, Provider, Usage
from .schemas import Assessment, JudgedAssessment, SourceRef, json_schema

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
    votes: list[str] | None = None  # status från varje oberoende körning
    judged: bool = False            # domaren avgjorde
    usage: Usage | None = None      # sammanlagd användning för alla anrop


def format_opinions(opinions: list[Assessment]) -> str:
    parts = []
    for i, a in enumerate(opinions, 1):
        src = "\n".join(f"  - {s.url}" for s in a.sources[:12]) or "  (inga)"
        parts.append(f"BEDÖMNING {i}: {a.status} (säkerhet {a.confidence})\n{a.explanation}\nKällor:\n{src}")
    return "\n\n".join(parts)


def assess_with_judge(provider: Provider, promise: dict, periods: list[GovPeriod], *, as_of: date,
                      search: bool = True, use_riksdagen: bool = True, runs: int = 2) -> AssessOutput:
    """Bedöm löftet `runs` gånger oberoende av varandra. Är de eniga gäller den statusen; annars
    avgör en domare som ser alla bedömningarnas motiveringar och källor."""
    usage = Usage()
    outs: list[AssessOutput] = []
    for _ in range(runs):
        o = assess_promise(provider, promise, periods, as_of=as_of, search=search, use_riksdagen=use_riksdagen)
        if o.assessment is None:  # ett nytt försök vid ogiltigt svar
            o = assess_promise(provider, promise, periods, as_of=as_of, search=search, use_riksdagen=use_riksdagen)
        if o.result:
            usage.add(o.result.usage)
        if o.assessment is not None:
            outs.append(o)
    if not outs:
        return AssessOutput(None, None, "alla körningar misslyckades", usage=usage)
    votes = [o.assessment.status for o in outs]
    if len(set(votes)) == 1:
        rank = {"hog": 0, "medel": 1, "lag": 2}
        best = min(outs, key=lambda o: rank.get(o.assessment.confidence, 3))
        a = best.assessment.model_copy(deep=True)
        urls = {s.url for s in a.sources}
        for o in outs:  # samla källorna från alla eniga körningar
            for s_ in o.assessment.sources:
                if s_.url not in urls:
                    a.sources.append(s_)
                    urls.add(s_.url)
        return AssessOutput(a, best.result, votes=votes, judged=False, usage=usage)
    j = assess_promise(provider, promise, periods, as_of=as_of, search=search, use_riksdagen=use_riksdagen,
                       judge_of=[o.assessment for o in outs])
    if j.result:
        usage.add(j.result.usage)
    if j.assessment is None:  # domaren misslyckades: ta den försiktigaste bedömningen och sänk säkerheten
        order = ["ej-verifierbar", "ej-infriat", "pagaende", "delvis-infriat", "infriat", "brutet"]
        o = min(outs, key=lambda o: order.index(o.assessment.status) if o.assessment.status in order else 9)
        a = o.assessment.model_copy(deep=True)
        a.confidence = "lag"
        return AssessOutput(a, o.result, votes=votes, judged=False, usage=usage)
    return AssessOutput(j.assessment, j.result, votes=votes, judged=True, usage=usage)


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


KIND_TEXT = {"atgard": "åtgärd", "utfall": "mål (ett resultat eller en nivå som ska uppnås)",
             "riktning": "riktning", "status_quo": "bevara (försvara något som finns eller stoppa något nytt)"}

# Skyddsnät om modellen ändå skriver systemets etiketter i den publika texten.
LABELS = {"delvis-infriat": "delvis infriat", "ej-infriat": "ej infriat", "ej-verifierbar": "ej verifierbart",
          "pagaende": "pågående", "status_quo": "bevara", "status quo": "bevara", "atgard": "åtgärd"}


def public_text(text: str) -> str:
    for k, v in LABELS.items():
        text = re.sub(rf"\b{re.escape(k)}\b", v, text, flags=re.I)
    return text


def final_text(nxt: str | None, horizon: int | None, allow_pending: bool) -> str:
    role = {"regeringsparti": "regeringsparti", "stödparti": "stödparti", "opposition": "i opposition",
            None: "okänd (ingen ny regering har tillträtt)"}[nxt]
    return prompts.ASSESS_FINAL.format(
        next_role=role, horizon=f"Löftet har tidshorisonten {horizon}." if horizon else "Löftet har ingen tidshorisont efter perioden.",
        pending=prompts.FINAL_PENDING_OK if allow_pending else prompts.FINAL_NO_PENDING)


def assess_promise(provider: Provider, promise: dict, periods: list[GovPeriod], *, as_of: date,
                   search: bool = True, use_riksdagen: bool = True, judge_of: list[Assessment] | None = None) -> AssessOutput:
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
        page=promise.get("page") or "?", quote=promise["quote"], specificity=promise.get("specificity") or "?", kind=KIND_TEXT.get(promise.get("kind"), "okänd"),
        final=final_text(nxt, horizon, allow_pending) if final else "", conditions=promise.get("conditions") or "inga angivna", term_start=term_start, term_end=term_end,
        mandate=mandate, as_of=as_of, riksdagen=riksdagen.format_docs(docs))
    try:
        system = prompts.ASSESS_SYSTEM
        if judge_of:
            system += prompts.JUDGE_ADDENDUM
            user += "\n\n" + format_opinions(judge_of)
        model = JudgedAssessment if judge_of else Assessment
        schema = json_schema(model)
        if judge_of:
            schema["required"] = sorted(set(schema.get("required", [])) | {"judge_note"})
        res = provider.generate(system=system, user=user, schema=schema, search=search)
        a = model.model_validate(res.data)
        a.explanation, a.tldr = public_text(a.explanation), public_text(a.tldr)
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
