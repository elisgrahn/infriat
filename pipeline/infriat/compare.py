"""Jämför modellers bedömningar mot varandra när det inte finns något facit.

Tre sorters mått:
  - överensstämmelse: hur ofta modellerna sätter samma status (exakt och "nära", dvs.
    infriat≈delvis-infriat och ej-infriat≈brutet), samt Cohens kappa, som räknar bort
    den överensstämmelse man skulle få av ren slump (0 = som slump, 1 = alltid lika)
  - kontrollerbara fakta: propositioner som modellen hänvisar till ska finnas hos riksdagen,
    och andelen primärkällor (riksdagen.se, regeringen.se)
  - var de är oense: de löftena är antingen svåra eller felbedömda och ska granskas först
"""
from __future__ import annotations

import re
from collections import Counter
from itertools import combinations

# Bara gradskillnad räknas som nära. ej-infriat och brutet skiljer sig i sak: brutet kräver att
# partiet hade makt och gick emot löftet (t.ex. L:s klimatlöften 2022), ej-infriat gör det inte.
NEAR = [{"infriat", "delvis-infriat"}]
PROP_RE = re.compile(r"[Pp]rop(?:osition)?\.?\s*(\d{4}/\d{2}):(\d{1,3})\b")


def near(a: str, b: str) -> bool:
    return a == b or any({a, b} <= g for g in NEAR)


def cohen_kappa(a: list[str], b: list[str]) -> float | None:
    n = len(a)
    if n == 0:
        return None
    po = sum(x == y for x, y in zip(a, b)) / n
    ca, cb = Counter(a), Counter(b)
    pe = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / (n * n)
    return 1.0 if pe == 1 else (po - pe) / (1 - pe)


def agreement(preds: dict[str, dict[str, str]]) -> dict:
    """preds: leverantör → {löftes-id: status}. Jämför bara löften som alla bedömt."""
    specs = list(preds)
    common = sorted(set.intersection(*(set(p) for p in preds.values()))) if preds else []
    pairs = []
    for s1, s2 in combinations(specs, 2):
        a = [preds[s1][k] for k in common]
        b = [preds[s2][k] for k in common]
        n = len(common) or 1
        pairs.append({"a": s1, "b": s2, "exact": sum(x == y for x, y in zip(a, b)) / n,
                      "near": sum(near(x, y) for x, y in zip(a, b)) / n, "kappa": cohen_kappa(a, b)})
    per_promise = {}
    for k in common:
        votes = Counter(preds[s][k] for s in specs)
        top, cnt = votes.most_common(1)[0]
        per_promise[k] = {"votes": {s: preds[s][k] for s in specs}, "majority": top if cnt > 1 else None,
                          "unanimous": cnt == len(specs)}
    with_majority = [k for k in common if per_promise[k]["majority"]]
    vs_majority = {s: (sum(preds[s][k] == per_promise[k]["majority"] for k in with_majority) / len(with_majority)
                       if with_majority else None) for s in specs}
    return {"n": len(common), "pairs": pairs, "per_promise": per_promise, "vs_majority": vs_majority,
            "unanimous": sum(p["unanimous"] for p in per_promise.values()),
            "distribution": {s: dict(Counter(preds[s][k] for k in common)) for s in specs}}


def cited_props(text: str) -> set[tuple[str, int]]:
    return {(rm, int(nr)) for rm, nr in PROP_RE.findall(text or "")}


def source_stats(assessments: list) -> dict:
    """assessments: lista av Assessment. Antal källor och andel primärkällor."""
    from .assess import source_kind
    kinds = Counter(source_kind(s.url) for a in assessments for s in a.sources)
    total = sum(kinds.values())
    return {"sources_per_assessment": total / len(assessments) if assessments else 0,
            "primary_share": (kinds["riksdagen"] + kinds["regeringen"]) / total if total else 0,
            "kinds": dict(kinds)}
