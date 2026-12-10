"""Facit: urval av löften att handbedöma och inläsning av ifyllda bedömningar.

Urvalet ska täcka alla statusar (annars mäts bara den vanligaste) och alla partier.
v1 bedömde bara Tidöpartierna, så urvalet blandar två grupper:
  - löften med v1-bedömning, jämnt fördelade över v1-status och sedan parti
  - löften från partierna som v1 inte bedömde alls (prövar oppositionsfallen,
    där `brutet` aldrig får sättas)
"""
from __future__ import annotations

import csv
import random
from collections import defaultdict
from pathlib import Path

SKIP = {"hoppa-over", "hoppa över", "?"}  # Elis vet inte: räknas inte
STATUSES = ["infriat", "delvis-infriat", "pagaende", "ej-infriat", "brutet", "ej-verifierbar"]

# Ordningen är vald för att gå att fylla i på mobilen: löftet och svarsrutorna först,
# sedan citatet, v1:s bedömning efter (för att inte styra) och id sist.
COLUMNS = ["nr", "parti", "lofte", "ditt_status", "kommentar", "citat", "sida",
           "v1_status", "v1_forklaring", "promise_id"]


def _round_robin(items: list[dict], key: str, rng: random.Random) -> list[dict]:
    """Blanda och varva grupper så att varje grupp kommer med tidigt i listan."""
    groups = defaultdict(list)
    for it in items:
        groups[it[key]].append(it)
    for g in groups.values():
        rng.shuffle(g)
    order = sorted(groups)
    rng.shuffle(order)
    out = []
    while any(groups.values()):
        for k in order:
            if groups[k]:
                out.append(groups[k].pop())
    return out


def _take_balanced(buckets: dict[str, list[dict]], n: int) -> list[dict]:
    """Ta n poster ur hinkarna, lika många ur varje; små hinkar lämnar över sin kvot."""
    picked, idx = [], {k: 0 for k in buckets}
    while len(picked) < n and any(idx[k] < len(v) for k, v in buckets.items()):
        for k in sorted(buckets):
            if len(picked) < n and idx[k] < len(buckets[k]):
                picked.append(buckets[k][idx[k]])
                idx[k] += 1
    return picked


def pick_sample(rows: list[dict], n: int = 40, seed: int = 2026, opposition_share: float = 0.2) -> list[dict]:
    """rows: {id, party, text, quote, page, v1_status, v1_explanation}; v1_status None om obedömt."""
    rng = random.Random(seed)
    rows = sorted(rows, key=lambda r: r["id"])  # samma urval oavsett i vilken ordning databasen svarar
    assessed = [r for r in rows if r.get("v1_status")]
    # Bara partier som v1 inte bedömde alls (oppositionen); obedömda SD-löften hoppas över.
    assessed_parties = {r["party"] for r in assessed}
    other = [r for r in rows if not r.get("v1_status") and r["party"] not in assessed_parties]
    n_other = round(n * opposition_share) if other else 0

    by_status = defaultdict(list)
    for r in assessed:
        by_status[r["v1_status"]].append(r)
    buckets = {st: _round_robin(items, "party", rng) for st, items in by_status.items()}
    picked = _take_balanced(buckets, n - n_other)

    by_party = defaultdict(list)
    for r in other:
        by_party[r["party"]].append(r)
    for g in by_party.values():
        rng.shuffle(g)
    picked += _take_balanced(by_party, n - len(picked))

    rng.shuffle(picked)
    return picked


def sheet_rows(sample: list[dict]) -> list[list]:
    rows = [COLUMNS]
    for i, r in enumerate(sample, 1):
        rows.append([i, r["party"], r["text"], "", "", r["quote"], r.get("page") or "",
                     r.get("v1_status") or "", r.get("v1_explanation") or "", r["id"]])
    return rows


def write_csv(sample: list[dict], path: str | Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows(sheet_rows(sample))


def read_labels(path: str | Path, as_of: str) -> tuple[list[dict], list[str]]:
    """Läs ifyllt facit (CSV, t.ex. nedladdat ur Google Kalkylark). Returnerar (rader, varningar)."""
    labels, warnings = [], []
    with open(path, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            st = (r.get("ditt_status") or "").strip().lower()
            if not st or st in SKIP:
                continue
            if st not in STATUSES:
                warnings.append(f"rad {r.get('nr') or r['promise_id']}: okänd status '{st}'")
                continue
            note = (r.get("kommentar") or "").strip() or None
            labels.append({"promise_id": r["promise_id"].strip(), "status": st, "as_of": as_of, "note": note})
    return labels, warnings


def pick_balanced(rows: list[dict], n: int = 40, seed: int = 2026, include: list[str] | None = None) -> list[dict]:
    """Urval utan v1-status (t.ex. ur en v2-extraktion): lika många per parti, och inom partiet
    varvat över löftestyp (kind). Löften i `include` kommer alltid med och räknas av från
    sitt partis kvot."""
    rng = random.Random(seed)
    rows = sorted(rows, key=lambda r: r["id"])
    wanted = set(include or [])
    forced = [r for r in rows if r["id"] in wanted]
    by_party = defaultdict(list)
    for r in rows:
        if r["id"] not in wanted:
            by_party[r["party"]].append(r)
    buckets = {p: _round_robin(items, "kind", rng) for p, items in sorted(by_party.items())}
    quota = n // max(len(buckets), 1)
    picked = list(forced)
    for p in sorted(buckets):
        k = max(quota - sum(r["party"] == p for r in forced), 0)
        picked += buckets[p][:k]
        buckets[p] = buckets[p][k:]
    picked += _take_balanced(buckets, n - len(picked))
    rng.shuffle(picked)
    return picked
