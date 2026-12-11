"""Riksdagens öppna data (gratis, ingen nyckel). Används för att ge modellen primärkällor
som underlag innan den eventuellt söker på webben."""
from __future__ import annotations

import re
from datetime import date

import httpx

API = "https://data.riksdagen.se/dokumentlista/"
DOC_TYPES = "prop,bet,sou,dir,ds"
STOP = set("och att det som en ett för med till av på är om inte vi ska vill i den de alla mer fler nya ny".split())


def keywords(text: str, n: int = 3) -> str:
    words = [w for w in re.findall(r"[a-zåäöé]{4,}", text.lower()) if w not in STOP]
    seen: list[str] = []
    for w in sorted(words, key=len, reverse=True):
        if w not in seen:
            seen.append(w)
    return " ".join(seen[:n])


def search(query: str, start: date, end: date, limit: int = 10, include_motions: bool = False) -> list[dict]:
    doktyp = DOC_TYPES + (",mot" if include_motions else "")
    try:
        r = httpx.get(API, params={"sok": query, "doktyp": doktyp, "from": start.isoformat(), "tom": end.isoformat(),
                                   "utformat": "json", "sz": limit, "sort": "rel"}, timeout=60)
        r.raise_for_status()
        items = (r.json().get("dokumentlista") or {}).get("dokument") or []
    except (httpx.HTTPError, ValueError):
        return []
    return [{
        "dok_id": d.get("dok_id"), "typ": d.get("doktyp"), "rm": d.get("rm"),
        "beteckning": d.get("beteckning"), "titel": d.get("titel"), "datum": d.get("datum"),
        "url": "https://data.riksdagen.se/dokument/" + (d.get("dok_id") or "") + ".html",
        "summary": _summary(d),
    } for d in items]


def _summary(d: dict) -> str:
    """Riksdagens egen kortsammanfattning (notis eller summary), så att modellen ser vad dokumentet
    faktiskt beslutar och inte bara titeln."""
    text = d.get("notis") or d.get("summary") or ""
    text = re.sub(r"<[^>]+>", " ", str(text))
    text = re.sub(r"\s+", " ", text).strip()
    if "överlämnar denna" in text:  # försättsblad (prop, skr), ingen sammanfattning av innehållet
        return ""
    return text[:700] + ("…" if len(text) > 700 else "")


def format_docs(docs: list[dict]) -> str:
    if not docs:
        return "(inga träffar)"
    return "\n".join(f"- {d['typ']} {d['rm']}:{d['beteckning']} ({d['datum']}) {d['titel']} – {d['url']}"
                     + (f"\n  Sammanfattning: {d['summary']}" if d.get("summary") else "") for d in docs)


def prop_exists(rm: str, nr: int) -> bool | None:
    """Finns proposition rm:nr (t.ex. 2023/24:13)? None om riksdagen inte svarar."""
    try:
        r = httpx.get(API, params={"doktyp": "prop", "rm": rm, "bet": str(nr), "utformat": "json", "sz": 20}, timeout=60)
        r.raise_for_status()
        items = (r.json().get("dokumentlista") or {}).get("dokument") or []
    except (httpx.HTTPError, ValueError):
        return None
    return any(d.get("rm") == rm and str(d.get("beteckning")) == str(nr) for d in items)


def search_many(queries: list[str], start: date, end: date, limit: int = 15, include_motions: bool = False) -> list[dict]:
    """Kör flera sökfrågor och slå ihop träffarna. Dokument som flera frågor hittar kommer först,
    sedan beslutsnära typer (prop, bet) före utredningar."""
    hits: dict[str, dict] = {}
    count: dict[str, int] = {}
    for q in dict.fromkeys(q.strip() for q in queries if q and q.strip()):
        for d in search(q, start, end, limit=10, include_motions=include_motions):
            key = d["dok_id"] or f"{d['rm']}:{d['beteckning']}:{d['typ']}"
            hits.setdefault(key, d)
            count[key] = count.get(key, 0) + 1
    order = {"prop": 0, "bet": 1, "dir": 2, "sou": 3, "ds": 4, "mot": 5}
    ranked = sorted(hits, key=lambda k: (-count[k], order.get(hits[k]["typ"], 9), hits[k].get("datum") or ""))
    return [hits[k] for k in ranked[:limit]]
