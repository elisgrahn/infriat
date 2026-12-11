"""Kommandoradsverktyg för pipelinen.

    infriat extract  --year 2026 --provider gemini:gemini-3.1-flash-lite [--party C] [--write] [--out ut/]
    infriat assess   --year 2022 --provider deepseek:deepseek-flash --limit 20 [--write]
    infriat eval-extract --year 2026 --party SD --providers gemini:...,deepseek:...
    infriat eval-assess  --providers gemini:...,deepseek:...,anthropic:...
    infriat compare-assess --providers gemini:...,deepseek:...,anthropic:... --limit 5 --out ut
    infriat label-sheet --n 40 --out facit.csv     (underlag för handgranskning)
    infriat label-import facit.csv
"""
from __future__ import annotations

import argparse
import csv
import json
import threading
from concurrent.futures import ThreadPoolExecutor
import os
import uuid
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path

from . import compare, labels, prompts
from .assess import GovPeriod, assess_promise, assess_with_judge, source_kind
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
def load_promises(db: DB, year: int, where: str, limit: int | None, ids: list[str] | None = None,
                  run: str | None = None, party: str | None = None) -> list[dict]:
    q = f"select=id,text,quote,page,specificity,conditions,kind,election_year,party_id,assessments(id,is_current,assessed_at)&election_year=eq.{year}&published=eq.true"
    if run:  # en extraktionskörning, publicerad eller ej (paraplylöften bedöms via sina delar)
        q = (f"select=id,text,quote,page,specificity,conditions,kind,election_year,party_id,assessments(id,is_current,assessed_at)"
             f"&extract_run_id=eq.{run}&is_umbrella=eq.false")
    if party:
        pid = next(p["id"] for p in db.select("parties") if p["abbreviation"] == party)
        q += f"&party_id=eq.{pid}"
    if ids:
        q = "select=id,text,quote,page,specificity,conditions,kind,election_year,party_id,assessments(id,is_current,assessed_at)&id=in.(" + ",".join(ids) + ")"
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
        "explanation": a.explanation, "tldr": a.tldr, "is_current": not is_eval,
        "votes": out.votes, "judged": out.judged, "judge_note": getattr(a, "judge_note", None) or None})[0]
    db.insert("sources", [{"assessment_id": row["id"], "url": s.url, "title": s.title, "kind": source_kind(s.url)}
                          for s in a.sources], returning=False)


def run_assessments(db: DB, provider, rows: list[dict], *, is_eval: bool, as_of: date, search: bool,
                    runs: int = 1, meta: dict | None = None, workers: int = 1) -> tuple[dict, Usage]:
    """Bedöm löftena och spara. Med runs > 1 bedöms varje löfte flera gånger och en domare avgör vid
    oenighet. Returnerar ({löftes-id: Assessment}, användning); `meta` fylls med röster per löfte."""
    parties = {p["id"]: p for p in db.select("parties")}
    gov = periods(db)
    version = prompts.ASSESS_VERSION + (f"+domare{runs}" if runs > 1 else "")
    run_id = start_run(db, "assess", provider, version, is_eval)
    usage, done = Usage(), {}
    lock = threading.Lock()

    def one(i: int, r: dict) -> None:
        p = parties[r["party_id"]]
        promise = {**r, "party_abbr": p["abbreviation"], "party_name": p["name"]}
        try:
            if runs > 1:
                out = assess_with_judge(provider, promise, gov, as_of=as_of, search=search, runs=runs)
                used = out.usage
            else:
                out = assess_promise(provider, promise, gov, as_of=as_of, search=search)
                used = out.result.usage if out.result else None
        except Exception as e:  # ett löfte som fallerar ska inte stoppa resten
            print(f"  [{i}/{len(rows)}] fel: {type(e).__name__}: {str(e)[:200]}", flush=True)
            return
        with lock:
            if used:
                usage.add(used)
        if out.assessment is None:
            print(f"  [{i}/{len(rows)}] fel: {(out.error or '')[:200]}", flush=True)
            return
        save_assessment(db, run_id, r["id"], out, is_eval)
        with lock:
            done[r["id"]] = out.assessment
            if meta is not None:
                meta[r["id"]] = {"votes": out.votes, "judged": out.judged}
        extra = f" [röster: {' / '.join(out.votes)}{', domare' if out.judged else ''}]" if out.votes else ""
        print(f"  [{i}/{len(rows)}] {p['abbreviation']}: {out.assessment.status} ({out.assessment.confidence}){extra} – {r['text'][:70]}", flush=True)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        list(pool.map(lambda x: one(*x), enumerate(rows, 1)))
    finish_run(db, run_id, provider, usage)
    print_usage(provider, usage)
    return done, usage


def cmd_assess(a) -> None:
    db = DB()
    provider = get_provider(a.provider)
    rows = load_promises(db, a.year, a.where, a.limit, run=a.run, party=a.party)
    as_of = date.fromisoformat(a.as_of) if a.as_of else date.today()
    print(f"Bedömer {len(rows)} löften med {provider.spec} per {as_of} ({a.runs} körningar, {a.workers} parallella)")
    run_assessments(db, provider, rows, is_eval=a.eval, as_of=as_of, search=not a.no_search, runs=a.runs,
                    workers=a.workers)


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
        done, _ = run_assessments(db, provider, rows, is_eval=True, as_of=as_of, search=not a.no_search)
        pred = {k: v.status for k, v in done.items()}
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
def sample_rows(db: DB) -> list[dict]:
    """2022 års löften med v1:s bedömning, i det format labels.pick_sample vill ha."""
    parties = {p["id"]: p["abbreviation"] for p in db.select("parties")}
    rows = []
    for r in db.select("promises", "select=id,party_id,text,quote,page,assessments(status,explanation,is_current)"
                                   "&election_year=eq.2022"):
        cur = [x for x in r["assessments"] if x["is_current"]]
        rows.append({"id": r["id"], "party": parties[r["party_id"]], "text": r["text"], "quote": r["quote"],
                     "page": r["page"], "v1_status": cur[0]["status"] if cur else None,
                     "v1_explanation": cur[0]["explanation"] if cur else None})
    return rows


def cmd_compare_assess(a) -> None:
    """Låt flera modeller bedöma samma löften och jämför dem med varandra (inget facit behövs)."""
    db = DB()
    include = a.include.split(",") if a.include else []
    if a.ids:
        ids = a.ids.split(",")
    elif a.run:
        parties = {p["id"]: p["abbreviation"] for p in db.select("parties")}
        pool = [{"id": r["id"], "party": parties[r["party_id"]], "kind": r["kind"] or ""} for r in
                db.select("promises", f"select=id,party_id,kind&extract_run_id=eq.{a.run}&is_umbrella=eq.false")]
        extra = [r for r in db.select("promises", "select=id,party_id,kind&id=in.(" + ",".join(include) + ")")
                 if r["id"] not in {x["id"] for x in pool}] if include else []
        pool += [{"id": r["id"], "party": parties[r["party_id"]], "kind": r["kind"] or ""} for r in extra]
        ids = [r["id"] for r in labels.pick_balanced(pool, a.n, a.seed, include)]
    else:
        ids = [r["id"] for r in labels.pick_sample(sample_rows(db), a.n, a.seed)]
    rows = load_promises(db, 2022, "all", None, ids=ids)
    rows.sort(key=lambda r: ids.index(r["id"]))
    rows = rows[: a.limit] if a.limit else rows
    as_of = date.fromisoformat(a.as_of)
    results, costs, metas = {}, {}, {}
    for spec in a.providers.split(","):
        provider = get_provider(spec)
        print(f"\n== {spec} ({len(rows)} löften)")
        metas[spec] = {}
        results[spec], usage = run_assessments(db, provider, rows, is_eval=True, as_of=as_of, search=not a.no_search,
                                               runs=a.runs, meta=metas[spec])
        cost = estimate_cost(provider.name, provider.model, usage)
        costs[spec] = cost if cost is not None else f"{usage.input_tokens // 1000}k/{usage.output_tokens // 1000}k tokens"
    report = compare_report(rows, results, costs)
    if a.runs > 1:
        report += "\n" + judge_report(rows, metas, results)
    print("\n" + report)
    if a.out:
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "jamforelse.md").write_text(report, encoding="utf-8")
        (out / "jamforelse.json").write_text(json.dumps({
            spec: {k: v.model_dump() for k, v in res.items()} for spec, res in results.items()},
            ensure_ascii=False, indent=1), encoding="utf-8")


def cmd_riksdagen_search(a) -> None:
    from . import riksdagen
    docs = riksdagen.search_many(a.queries, date.fromisoformat(a.start), date.fromisoformat(a.end))
    print(riksdagen.format_docs(docs))


def judge_report(rows: list[dict], metas: dict, results: dict) -> str:
    text = {r["id"]: r["text"] for r in rows}
    L = []
    for spec, meta in metas.items():
        n = len(meta)
        judged = [k for k, m in meta.items() if m["judged"]]
        agree = sum(1 for m in meta.values() if m["votes"] and len(set(m["votes"])) == 1)
        L += [f"## Domare: {spec}", "", f"Eniga körningar: {agree} av {n}. Domaren avgjorde: {len(judged)}.", ""]
        for k in judged:
            L.append(f"- {' / '.join(meta[k]['votes'])} → **{results[spec][k].status}** – {text.get(k, k)[:90]}")
        L.append("")
    return "\n".join(L)


def compare_report(rows: list[dict], results: dict, costs: dict) -> str:
    from . import riksdagen
    preds = {s: {k: v.status for k, v in res.items()} for s, res in results.items()}
    ag = compare.agreement(preds)
    text = {r["id"]: r["text"] for r in rows}
    L = [f"# Jämförelse av bedömningar ({ag['n']} löften, alla eniga om {ag['unanimous']})", "",
         "| leverantör | kostnad | lika majoriteten | källor/bedömning | primärkällor | prop. som finns | statusfördelning |",
         "|---|---|---|---|---|---|---|"]
    prop_cache: dict = {}
    for s, res in results.items():
        st = compare.source_stats(list(res.values()))
        props = set().union(*(compare.cited_props(v.explanation) for v in res.values())) if res else set()
        for p in props:
            if p not in prop_cache:
                prop_cache[p] = riksdagen.prop_exists(*p)
        ok = sum(prop_cache[p] is True for p in props)
        checked = sum(prop_cache[p] is not None for p in props)
        vm = ag["vs_majority"].get(s)
        c = costs.get(s)
        L.append(f"| {s} | {'?' if c is None else c if isinstance(c, str) else f'${c:.2f}'} | {'–' if vm is None else f'{vm:.0%}'} "
                 f"| {st['sources_per_assessment']:.1f} | {st['primary_share']:.0%} | {ok}/{checked} "
                 f"| {', '.join(f'{k} {v}' for k, v in sorted(ag['distribution'][s].items()))} |")
    L += ["", "| par | exakt | nära | kappa |", "|---|---|---|---|"]
    for p in ag["pairs"]:
        kappa = "–" if p["kappa"] is None else f"{p['kappa']:.2f}"
        L.append(f"| {p['a']} – {p['b']} | {p['exact']:.0%} | {p['near']:.0%} | {kappa} |")
    missing = [p for p, v in prop_cache.items() if v is False]
    if missing:
        L += ["", "Propositioner som inte hittades hos riksdagen (möjligen påhittade): "
              + ", ".join(f"{rm}:{nr}" for rm, nr in sorted(missing))]
    L += ["", "## Oeniga löften (granska dessa först)", ""]
    for k, p in ag["per_promise"].items():
        if not p["unanimous"]:
            votes = ", ".join(f"{s.split(':')[0]}: {v}" for s, v in p["votes"].items())
            L.append(f"- {text.get(k, k)[:90]} — {votes}")
    return "\n".join(L)


def cmd_probe(a) -> None:
    """Bedöm ett enda löfte och visa vad leverantören faktiskt svarade: sökningar, källor och
    svarets struktur (utan innehåll). För att felsöka t.ex. om Gemini verkligen söker."""
    from .llm import find_key, shape
    db = DB()
    rows = load_promises(db, 2022, "all", None, ids=[a.id])
    parties = {p["id"]: p for p in db.select("parties")}
    p = parties[rows[0]["party_id"]]
    provider = get_provider(a.provider)
    out = assess_promise(provider, {**rows[0], "party_abbr": p["abbreviation"], "party_name": p["name"]},
                         periods(db), as_of=date.fromisoformat(a.as_of), search=True)
    if out.result:
        print("användning:", out.result.usage)
        print("leverantörens källor:", [c["url"] for c in out.result.citations])
    if out.assessment:
        print("status:", out.assessment.status, "| modellens källor:", [s.url for s in out.assessment.sources])
    else:
        print("fel:", out.error)
    raw = provider.last_raw
    if raw is not None:
        print("sökfrågor:", find_key(raw, "webSearchQueries"))
        print("svarets struktur:", json.dumps(shape({k: v for k, v in raw.items()}), ensure_ascii=False))


def cmd_probe_search(a) -> None:
    """Prova varianter av Geminis sökverktyg på en enkel aktuell fråga och visa om svaret är sökförankrat."""
    import os
    import httpx as hx
    key = os.environ["GEMINI_API_KEY"]
    q = "Vad beslutade Sveriges riksdag om rotavdraget våren 2025? Sök på webben och svara kort med datum."
    for model in a.models.split(","):
        for tool in ({"googleSearch": {}}, {"google_search": {}}):
            body = {"contents": [{"role": "user", "parts": [{"text": q}]}], "tools": [tool]}
            r = hx.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                        headers={"x-goog-api-key": key}, json=body, timeout=120)
            if r.status_code >= 400:
                print(f"{model} {list(tool)[0]}: HTTP {r.status_code} {r.text[:300]}")
                continue
            d = r.json()
            meta = (d.get("candidates") or [{}])[0].get("groundingMetadata") or {}
            print(f"{model} {list(tool)[0]}: frågor={meta.get('webSearchQueries')} träffar={len(meta.get('groundingChunks') or [])} "
                  f"nycklar={list(meta)} usage={d.get('usageMetadata')}")


def cmd_label_sheet(a) -> None:
    """Urval av 2022 års löften att handbedöma (se labels.pick_sample)."""
    sample = labels.pick_sample(sample_rows(DB()), a.n, a.seed)
    labels.write_csv(sample, a.out)
    print(f"Skrev {len(sample)} rader till {a.out}: " + ", ".join(
        f"{k}: {v}" for k, v in sorted(Counter(r["v1_status"] or "obedömt" for r in sample).items())))
    print("Fyll i ditt_status (" + ", ".join(labels.STATUSES) + ").")


def cmd_label_import(a) -> None:
    rows, warnings = labels.read_labels(a.file, a.as_of)
    for w in warnings:
        print("varning:", w)
    if a.dry_run:
        print(f"{len(rows)} facitrader skulle importeras: " + ", ".join(
            f"{k}: {v}" for k, v in Counter(r["status"] for r in rows).most_common()))
        return
    DB().upsert("eval_labels", rows)
    print(f"Importerade {len(rows)} facitrader.")


def cmd_export_page(args) -> None:
    """Skriv löften och aktuella bedömningar för en extraktionskörning som kompakt JSON (läsvyn)."""
    db = DB()
    parties = {p["id"]: p["abbreviation"] for p in db.select("parties")}
    ids = [i for i in (args.include or "").split(",") if i]
    cols = "select=id,party_id,text,quote,page,category,kind,specificity,is_umbrella,legacy_id"
    rows = db.select("promises", f"{cols}&extract_run_id=eq.{args.run}&order=page")
    if ids:
        rows += db.select("promises", f"{cols}&id=in.({','.join(ids)})")
    cur = {}
    pids = [r["id"] for r in rows]
    for i in range(0, len(pids), 150):
        q = ("select=promise_id,status,confidence,explanation,tldr,votes,judged,sources(url,title,kind)"
             f"&is_current=eq.true&promise_id=in.({','.join(pids[i:i + 150])})")
        for a in db.select("assessments", q):
            cur[a["promise_id"]] = a
    out = []
    for r in rows:
        x = {"i": r["id"], "p": parties.get(r["party_id"]), "t": r["text"], "q": r["quote"], "pg": r["page"],
             "c": r["category"], "k": r["kind"], "s": r["specificity"]}
        if r.get("is_umbrella"):
            x["u"] = True
        if r["id"] in ids:
            x["v1"] = True
        a = cur.get(r["id"])
        if a:
            x["a"] = {"st": a["status"], "cf": a["confidence"], "ex": a["explanation"], "tl": a["tldr"],
                      "v": a.get("votes"), "j": a.get("judged"),
                      "src": [{"u": s["url"], "t": s["title"], "k": s["kind"]} for s in a.get("sources") or []]}
        out.append(x)
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "data.json"), "w") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print(f"{len(out)} löften, {sum(1 for x in out if 'a' in x)} bedömda -> {args.out}/data.json")
    if args.log:  # komprimerat i loggen, för miljöer som inte kan hämta GitHubs artefakter
        import base64, gzip
        b = base64.b64encode(gzip.compress(json.dumps(out, ensure_ascii=False).encode())).decode()
        print("EXPORT-BEGIN")
        for i in range(0, len(b), 4000):
            print("EXPORT " + b[i:i + 4000])
        print("EXPORT-END")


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
    s.add_argument("--runs", type=int, default=2, help="oberoende bedömningar per löfte; domare vid oenighet (1 = av)")
    s.add_argument("--run", help="bedöm löftena från en extraktionskörning (även opublicerade)")
    s.add_argument("--party", help="bara ett parti, t.ex. SD")
    s.add_argument("--as-of", help="bedömningsdatum (standard: i dag)")
    s.add_argument("--workers", type=int, default=6, help="löften som bedöms parallellt")
    s.add_argument("--eval", action="store_true", help="spara som utvärdering (inte is_current)")
    s.set_defaults(fn=cmd_assess)

    ea = sub.add_parser("eval-assess")
    ea.add_argument("--providers", required=True)
    ea.add_argument("--limit", type=int)
    ea.add_argument("--no-search", action="store_true")
    ea.set_defaults(fn=cmd_eval_assess)

    rs = sub.add_parser("riksdagen-search", help="visa vad riksdagens sökning ger (gratis, för felsökning)")
    rs.add_argument("queries", nargs="+")
    rs.add_argument("--from", dest="start", default="2022-09-26")
    rs.add_argument("--to", dest="end", default="2026-09-13")
    rs.set_defaults(fn=cmd_riksdagen_search)

    ca = sub.add_parser("compare-assess", help="flera modeller bedömer samma löften; jämförs mot varandra")
    ca.add_argument("--providers", required=True)
    ca.add_argument("--n", type=int, default=40, help="antal löften i urvalet (samma urval som label-sheet)")
    ca.add_argument("--seed", type=int, default=2026)
    ca.add_argument("--ids", help="kommaseparerade löftes-id i stället för urvalet")
    ca.add_argument("--run", help="välj ur en extraktionskörning (jämnt per parti och löftestyp)")
    ca.add_argument("--include", help="löftes-id som alltid ska med i urvalet")
    ca.add_argument("--limit", type=int, help="bara de första N i urvalet (provkörning)")
    ca.add_argument("--as-of", default="2026-09-13")
    ca.add_argument("--no-search", action="store_true")
    ca.add_argument("--runs", type=int, default=1, help="2 = två körningar per löfte och domare vid oenighet")
    ca.add_argument("--out")
    ca.set_defaults(fn=cmd_compare_assess)

    pr = sub.add_parser("probe", help="ett löfte, en leverantör: visa sökningar och svarets struktur")
    pr.add_argument("--provider", required=True)
    pr.add_argument("--id", required=True)
    pr.add_argument("--as-of", default="2026-09-13")
    pr.set_defaults(fn=cmd_probe)

    ps = sub.add_parser("probe-search", help="prova Geminis sökverktyg på en enkel fråga")
    ps.add_argument("--models", default="gemini-3.1-flash-lite,gemini-3.5-flash-lite,gemini-2.5-flash")
    ps.set_defaults(fn=cmd_probe_search)

    xp = sub.add_parser("export-page", help="löften och bedömningar som JSON för läsvyn (gratis)")
    xp.add_argument("--run", required=True)
    xp.add_argument("--include", default="")
    xp.add_argument("--out", default="ut")
    xp.add_argument("--log", action="store_true", help="skriv även datan komprimerad i loggen")
    xp.set_defaults(fn=cmd_export_page)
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
    li.add_argument("--dry-run", action="store_true")
    li.set_defaults(fn=cmd_label_import)

    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
