"""Kommandoradsverktyg för pipelinen.

    infriat extract  --year 2026 --provider gemini:gemini-3.1-flash-lite [--party C] [--write] [--out ut/]
    infriat assess   --year 2022 --provider deepseek:deepseek-flash --limit 20 [--write]
    infriat eval-extract --year 2026 --party SD --providers gemini:...,deepseek:...
    infriat eval-assess  --providers gemini:...,deepseek:...,anthropic:...
    infriat label-sheet --n 40 --out facit.csv     (underlag för handgranskning)
    infriat label-import facit.csv
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import uuid
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path

from . import prompts
from .assess import GovPeriod, assess_promise, source_kind
from .db import DB
from .extract import compare_to_reference, extract_manifest
from .llm import Usage, estimate_cost, get_provider
from .manifest import manifest_path, read_pages
from .verify import locate

PARTIES = ["S", "M", "SD", "C", "V", "KD", "MP", "L"]


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def party_rows(db: DB | None) -> dict[str, dict]:
    if db is None:
        names = {"S": "Socialdemokraterna", "M": "Moderaterna", "SD": "Sverigedemokraterna", "C": "Centerpartiet",
                 "V": "Vänsterpartiet", "KD": "Kristdemokraterna", "MP": "Miljöpartiet", "L": "Liberalerna"}
        return {k: {"id": None, "abbreviation": k, "name": v} for k, v in names.items()}
    return {p["abbreviation"]: p for p in db.select("parties")}


def periods(db: DB) -> list[GovPeriod]:
    out = []
    for g in db.select("government_periods", "select=*&order=start_date"):
        out.append(GovPeriod(g["name"], date.fromisoformat(g["start_date"]),
                             date.fromisoformat(g["end_date"]) if g["end_date"] else None, g["governing"], g["support"] or []))
    return out


def start_run(db: DB, kind: str, provider, prompt_version: str, is_eval: bool, note: str | None = None) -> str:
    return db.insert("runs", {"kind": kind, "provider": provider.name, "model": provider.model,
                              "prompt_version": prompt_version, "is_eval": is_eval, "note": note})[0]["id"]


def finish_run(db: DB, run_id: str, provider, usage: Usage) -> None:
    db.update("runs", f"id=eq.{run_id}", {
        "finished_at": now(), "input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens,
        "search_requests": usage.search_requests, "cost_usd": estimate_cost(provider.name, provider.model, usage) or 0})


def print_usage(provider, usage: Usage) -> None:
    cost = estimate_cost(provider.name, provider.model, usage)
    print(f"  tokens in/ut: {usage.input_tokens:,}/{usage.output_tokens:,}, sökningar: {usage.search_requests}, "
          f"kostnad på betalnivå: {'okänd' if cost is None else f'${cost:.4f}'}")


# ---------------------------------------------------------------- extract
def cmd_extract(a) -> None:
    provider = get_provider(a.provider)
    db = DB() if a.write else None
    parties = party_rows(db)
    out_dir = Path(a.out) if a.out else None
    total = Usage()
    all_stats: dict[str, dict] = {}
    run_id = start_run(db, "extract", provider, prompts.EXTRACT_VERSION, a.eval) if db else None
    manifests = {}
    if db:
        for m in db.select("manifests", f"select=id,party_id&election_year=eq.{a.year}"):
            manifests[m["party_id"]] = m["id"]
    for abbr in a.party or PARTIES:
        p = parties[abbr]
        pdf = manifest_path(a.year, abbr)
        print(f"{abbr} {a.year}: {pdf.name}")
        pages = read_pages(pdf)
        res = extract_manifest(provider, pages, party_name=p["name"], party_abbr=abbr, year=a.year, max_words=a.chunk_words)
        total.add(res.usage)
        st = res.stats()
        all_stats[abbr] = st
        print(f"  {st['godkanda']} löften: {st['konkreta']} konkreta + {st['paraply']} paraplylöften. "
              f"{st['sammanslagna']} upprepningar sammanslagna ({st['uppgraderade']} uppgraderade), "
              f"{st['flera_citat']} med flera citat, {st['uppdelade']} från uppdelade meningar, "
              f"{st['lankar']} länkar, {st['med_villkor']} med villkor")
        print(f"  nekade citat: {st['nekade']} (nära {st['nara']}, omformulerade {st['omformulerat']}, påhittade {st['paahittat']})")
        print(f"  typer: {st['typer']}  specificitet: {st['specificitet']}")
        ids = {fp.pid: str(uuid.uuid4()) for fp in res.promises}
        rows = [{
            "id": ids[fp.pid], "text": fp.promise.text, "quote": fp.quotes[0].quote, "page": fp.page,
            "quote_verified": True, "category": fp.promise.category, "kind": fp.promise.kind,
            "specificity": fp.promise.specificity, "is_status_quo": fp.promise.kind == "status_quo",
            "is_red_line": fp.promise.is_red_line, "conditions": fp.promise.conditions,
            "is_umbrella": fp.is_umbrella,
        } for fp in res.promises]
        quote_rows = [{"promise_id": ids[fp.pid], "quote": q.quote, "page": q.page, "is_primary": i == 0}
                      for fp in res.promises for i, q in enumerate(fp.quotes)]
        firsts = {fp.pid: fp.quotes[0].quote for fp in res.promises}
        links: dict[frozenset, dict] = {}
        for fp in res.promises:
            for other in fp.related:
                rel = "delar_citat" if firsts[fp.pid] == firsts[other] else "relaterat"
                links.setdefault(frozenset((fp.pid, other)), {"a": ids[fp.pid], "b": ids[other], "relation": rel})
        for fp in res.promises:
            for child in fp.children:  # preciseras_av vinner över andra länktyper
                links[frozenset((fp.pid, child))] = {"a": ids[fp.pid], "b": ids[child], "relation": "preciseras_av"}
        link_rows = list(links.values())
        if out_dir:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / f"{a.year}-{abbr.lower()}.json").write_text(json.dumps({
                "party": abbr, "provider": provider.spec, "prompt_version": prompts.EXTRACT_VERSION, "stats": st,
                "promises": [{**r, "quotes": [q for q in quote_rows if q["promise_id"] == r["id"]]} for r in rows],
                "links": link_rows,
                "rejected": [{"text": r.promise.text, "quote": r.promise.quote, "page_hint": r.promise.page,
                              "best_page": r.page, "score": round(r.score, 1), "best_snippet": r.snippet} for r in res.rejected],
                "errors": res.errors}, ensure_ascii=False, indent=2))
        if db:
            for r in rows:
                r.update({"manifest_id": manifests[p["id"]], "party_id": p["id"], "election_year": a.year,
                          "extract_run_id": run_id, "published": not a.eval})
            db.insert("promises", rows, returning=False)
            db.insert("promise_quotes", quote_rows, returning=False)
            db.insert("promise_links", link_rows, returning=False)
            db.insert("rejected_quotes", [{
                "run_id": run_id, "manifest_id": manifests[p["id"]], "text": r.promise.text, "quote": r.promise.quote,
                "page_hint": r.promise.page, "best_page": r.page, "score": round(r.score, 1), "best_snippet": r.snippet,
            } for r in res.rejected], returning=False)
    keys = ["foreslagna", "godkanda", "konkreta", "paraply", "sammanslagna", "uppgraderade", "uppdelade", "lankar",
            "med_villkor", "nekade", "nara", "omformulerat", "paahittat"]
    tot = {k: sum(s[k] for s in all_stats.values()) for k in keys} if all_stats else {}
    if tot:
        print(f"TOTALT: {tot['godkanda']} löften ({tot['konkreta']} konkreta, {tot['paraply']} paraply) av {tot['foreslagna']} förslag; "
              f"{tot['sammanslagna']} upprepningar sammanslagna; "
              f"nekade citat {tot['nekade']} (nära {tot['nara']}, omformulerade {tot['omformulerat']}, påhittade {tot['paahittat']})")
    print_usage(provider, total)
    if db:
        finish_run(db, run_id, provider, total)
        db.update("runs", f"id=eq.{run_id}", {"stats": {"total": tot, "per_parti": all_stats}})
        print(f"  körning {run_id} sparad")


def cmd_eval_extract(a) -> None:
    """Kör flera leverantörer på samma manifest och jämför antal, verifieringsgrad och överlapp."""
    parties = party_rows(None)
    results = {}
    for spec in a.providers.split(","):
        provider = get_provider(spec)
        found, usage, rates = [], Usage(), []
        for abbr in a.party or PARTIES:
            pages = read_pages(manifest_path(a.year, abbr))
            res = extract_manifest(provider, pages, party_name=parties[abbr]["name"], party_abbr=abbr, year=a.year,
                                   log=lambda *_: None)
            found += [fp.promise.text for fp in res.promises]
            usage.add(res.usage)
            rates.append(res.verification_rate)
        results[spec] = (found, usage, sum(rates) / len(rates), provider)
    specs = list(results)
    print(f"{'leverantör':40} {'löften':>7} {'verif.':>7} {'kostnad':>9}")
    for s in specs:
        found, usage, rate, prov = results[s]
        cost = estimate_cost(prov.name, prov.model, usage)
        print(f"{s:40} {len(found):>7} {rate:>7.0%} {'?' if cost is None else f'${cost:.3f}':>9}")
    for i, s1 in enumerate(specs):
        for s2 in specs[i + 1:]:
            c = compare_to_reference(results[s1][0], results[s2][0])
            print(f"överlapp: {s1} täcker {c['recall']:.0%} av {s2}")


# ---------------------------------------------------------------- assess
def load_promises(db: DB, year: int, where: str, limit: int | None, ids: list[str] | None = None) -> list[dict]:
    q = f"select=id,text,quote,page,specificity,conditions,election_year,party_id,assessments(id,is_current,assessed_at)&election_year=eq.{year}&published=eq.true"
    if ids:
        q = "select=id,text,quote,page,specificity,conditions,election_year,party_id,assessments(id,is_current,assessed_at)&id=in.(" + ",".join(ids) + ")"
    rows = db.select("promises", q)
    if where == "pending":
        rows = [r for r in rows if not any(x["is_current"] for x in r["assessments"])]
    elif where == "oldest":
        def last(r):
            cur = [x["assessed_at"] for x in r["assessments"] if x["is_current"]]
            return cur[0] if cur else ""
        rows.sort(key=last)
    return rows[:limit] if limit else rows


def save_assessment(db: DB, run_id: str, promise_id: str, out, is_eval: bool) -> None:
    a = out.assessment
    if not is_eval:
        db.update("assessments", f"promise_id=eq.{promise_id}&is_current=eq.true", {"is_current": False})
    row = db.insert("assessments", {
        "promise_id": promise_id, "run_id": run_id, "status": a.status, "confidence": a.confidence,
        "explanation": a.explanation, "tldr": a.tldr, "is_current": not is_eval})[0]
    db.insert("sources", [{"assessment_id": row["id"], "url": s.url, "title": s.title, "kind": source_kind(s.url)}
                          for s in a.sources], returning=False)


def run_assessments(db: DB, provider, rows: list[dict], *, is_eval: bool, as_of: date, search: bool) -> dict[str, str]:
    parties = {p["id"]: p for p in db.select("parties")}
    gov = periods(db)
    run_id = start_run(db, "assess", provider, prompts.ASSESS_VERSION, is_eval)
    usage, predicted = Usage(), {}
    for i, r in enumerate(rows, 1):
        p = parties[r["party_id"]]
        promise = {**r, "party_abbr": p["abbreviation"], "party_name": p["name"]}
        out = assess_promise(provider, promise, gov, as_of=as_of, search=search)
        if out.assessment is None:
            print(f"  [{i}/{len(rows)}] fel: {out.error[:200]}")
            continue
        usage.add(out.result.usage)
        predicted[r["id"]] = out.assessment.status
        save_assessment(db, run_id, r["id"], out, is_eval)
        print(f"  [{i}/{len(rows)}] {p['abbreviation']}: {out.assessment.status} ({out.assessment.confidence}) – {r['text'][:70]}")
    finish_run(db, run_id, provider, usage)
    print_usage(provider, usage)
    return predicted


def cmd_assess(a) -> None:
    db = DB()
    provider = get_provider(a.provider)
    rows = load_promises(db, a.year, a.where, a.limit)
    print(f"Bedömer {len(rows)} löften med {provider.spec}")
    run_assessments(db, provider, rows, is_eval=False, as_of=date.today(), search=not a.no_search)


def cmd_eval_assess(a) -> None:
    db = DB()
    labels = {l["promise_id"]: l for l in db.select("eval_labels")}
    if not labels:
        sys.exit("Facit saknas. Kör label-sheet, fyll i, och label-import först.")
    ids = list(labels)[: a.limit] if a.limit else list(labels)
    rows = load_promises(db, 2022, "all", None, ids=ids)
    summary = []
    for spec in a.providers.split(","):
        provider = get_provider(spec)
        print(f"\n== {spec} ({len(rows)} löften)")
        as_of = date.fromisoformat(max(l["as_of"] for l in labels.values()))
        pred = run_assessments(db, provider, rows, is_eval=True, as_of=as_of, search=not a.no_search)
        gold = {k: labels[k]["status"] for k in pred}
        correct = sum(pred[k] == gold[k] for k in pred)
        near = sum(pred[k] == gold[k] or {pred[k], gold[k]} <= {"infriat", "delvis-infriat"}
                   or {pred[k], gold[k]} <= {"ej-infriat", "brutet"} for k in pred)
        conf = Counter((gold[k], pred[k]) for k in pred)
        summary.append((spec, len(pred), correct, near))
        print("  förväxlingar (facit → modell):", ", ".join(f"{g}→{p}: {n}" for (g, p), n in conf.most_common() if g != p) or "inga")
    print(f"\n{'leverantör':40} {'n':>4} {'exakt':>7} {'nära':>7}")
    for spec, n, c, near in summary:
        print(f"{spec:40} {n:>4} {c / n if n else 0:>7.0%} {near / n if n else 0:>7.0%}")


def cmd_verify_quotes(a) -> None:
    """Kontrollera befintliga löftens citat mot PDF:en och rätta sidnummer (t.ex. v1-data)."""
    db = DB()
    parties = {p["id"]: p["abbreviation"] for p in db.select("parties")}
    rows = db.select("promises", f"select=id,party_id,quote,page,quote_verified&election_year=eq.{a.year}")
    pages = {abbr: read_pages(manifest_path(a.year, abbr)) for abbr in set(parties.values())}
    ok = changed = 0
    for r in rows:
        m = locate(r["quote"], pages[parties[r["party_id"]]], hint=r["page"])
        ok += m.verified
        new = {"quote_verified": m.verified, **({"page": m.page} if m.verified else {})}
        if new.get("page", r["page"]) != r["page"] or m.verified != r["quote_verified"]:
            changed += 1
            if a.write:
                db.update("promises", f"id=eq.{r['id']}", new)
    print(f"{ok}/{len(rows)} citat verifierade, {changed} rader {'uppdaterade' if a.write else 'skulle uppdateras'}")


# ---------------------------------------------------------------- facit
def cmd_label_sheet(a) -> None:
    """Stratifierat urval av 2022 års bedömda löften, med v1:s bedömning som utgångspunkt."""
    db = DB()
    parties = {p["id"]: p["abbreviation"] for p in db.select("parties")}
    rows = db.select("promises", "select=id,party_id,text,quote,page,assessments(status,explanation,is_current)"
                                 "&election_year=eq.2022")
    by_status = defaultdict(list)
    for r in rows:
        cur = [x for x in r["assessments"] if x["is_current"]]
        if cur:
            by_status[cur[0]["status"]].append((r, cur[0]))
    rng = random.Random(a.seed)
    picked = []
    per = max(1, a.n // len(by_status))
    for st, items in by_status.items():
        rng.shuffle(items)
        picked += items[:per]
    rng.shuffle(picked)
    with open(a.out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["promise_id", "parti", "lofte", "citat", "v1_status", "v1_forklaring", "ditt_status", "kommentar"])
        for r, cur in picked[: a.n]:
            w.writerow([r["id"], parties[r["party_id"]], r["text"], r["quote"], cur["status"], cur["explanation"], "", ""])
    print(f"Skrev {min(a.n, len(picked))} rader till {a.out}. Fyll i kolumnen ditt_status "
          "(infriat, delvis-infriat, pagaende, ej-infriat, brutet, ej-verifierbar).")


def cmd_label_import(a) -> None:
    db = DB()
    valid = {"infriat", "delvis-infriat", "pagaende", "ej-infriat", "brutet", "ej-verifierbar"}
    rows = []
    with open(a.file, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            st = (r.get("ditt_status") or "").strip()
            if st in valid:
                rows.append({"promise_id": r["promise_id"], "status": st, "as_of": a.as_of, "note": r.get("kommentar") or None})
    db.insert("eval_labels", rows, returning=False)
    print(f"Importerade {len(rows)} facitrader.")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="infriat")
    sub = ap.add_subparsers(dest="cmd", required=True)

    e = sub.add_parser("extract")
    e.add_argument("--year", type=int, required=True)
    e.add_argument("--party", action="append", choices=PARTIES)
    e.add_argument("--provider", default="gemini:gemini-3.1-flash-lite")
    e.add_argument("--write", action="store_true", help="spara i Supabase")
    e.add_argument("--eval", action="store_true", help="markera körningen som utvärdering (publiceras inte)")
    e.add_argument("--out", help="mapp för JSON-resultat")
    e.add_argument("--chunk-words", type=int, default=1200)
    e.set_defaults(fn=cmd_extract)

    ee = sub.add_parser("eval-extract")
    ee.add_argument("--year", type=int, default=2026)
    ee.add_argument("--party", action="append", choices=PARTIES)
    ee.add_argument("--providers", required=True)
    ee.set_defaults(fn=cmd_eval_extract)

    s = sub.add_parser("assess")
    s.add_argument("--year", type=int, required=True)
    s.add_argument("--provider", default="deepseek:deepseek-flash")
    s.add_argument("--where", choices=["pending", "oldest", "all"], default="pending")
    s.add_argument("--limit", type=int, default=20)
    s.add_argument("--no-search", action="store_true")
    s.set_defaults(fn=cmd_assess)

    ea = sub.add_parser("eval-assess")
    ea.add_argument("--providers", required=True)
    ea.add_argument("--limit", type=int)
    ea.add_argument("--no-search", action="store_true")
    ea.set_defaults(fn=cmd_eval_assess)

    vq = sub.add_parser("verify-quotes")
    vq.add_argument("--year", type=int, required=True)
    vq.add_argument("--write", action="store_true")
    vq.set_defaults(fn=cmd_verify_quotes)

    ls = sub.add_parser("label-sheet")
    ls.add_argument("--n", type=int, default=40)
    ls.add_argument("--seed", type=int, default=2026)
    ls.add_argument("--out", default="facit.csv")
    ls.set_defaults(fn=cmd_label_sheet)

    li = sub.add_parser("label-import")
    li.add_argument("file")
    li.add_argument("--as-of", default="2026-09-13", help="datum som facit gäller per (mandatperiodens slut)")
    li.set_defaults(fn=cmd_label_import)

    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
