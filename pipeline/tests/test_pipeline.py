from datetime import date

import pytest

from infriat.assess import GovPeriod, assess_promise, mandate_text
from infriat.llm import FakeProvider, parse_json
from infriat.manifest import chunk_pages, manifest_path, read_pages
from infriat.schemas import Assessment, ExtractionResult, json_schema
from infriat.verify import locate

PERIODS = [
    GovPeriod("Kristersson I", date(2022, 10, 18), date(2026, 12, 3), ["M", "KD", "L"], ["SD"]),
    GovPeriod("Kristersson II", date(2026, 12, 4), None, ["M", "C", "KD", "L"], []),
]


@pytest.fixture(scope="module")
def sd_pages():
    return read_pages(manifest_path(2026, "SD"))


def test_all_manifests_readable():
    for year in (2022, 2026):
        for p in ["S", "M", "SD", "C", "V", "KD", "MP", "L"]:
            pages = read_pages(manifest_path(year, p))
            assert len(pages) > 3 and sum(len(x.split()) for x in pages) > 1000, (year, p)


def test_locate_exact_and_page(sd_pages):
    page = next(i for i, p in enumerate(sd_pages) if len(p.split()) > 80)
    words = sd_pages[page].split()
    quote = " ".join(words[20:40])
    m = locate(quote, sd_pages)
    assert m.verified and m.page == page + 1


def test_locate_rejects_fabrication(sd_pages):
    m = locate("Vi lovar att bygga en bro till månen före år 2030 och ge alla gratis glass", sd_pages)
    assert not m.verified


def test_locate_tolerates_typography(sd_pages):
    page = next(i for i, p in enumerate(sd_pages) if len(p.split()) > 80)
    quote = " ".join(sd_pages[page].split()[30:50]).upper().replace(" ", "  ")
    assert locate(quote, sd_pages).verified


def test_chunks_keep_page_markers(sd_pages):
    chunks = chunk_pages(sd_pages, max_words=800)
    assert len(chunks) > 1
    assert all("[[SIDA" in c.text for c in chunks)
    assert chunks[0].first_page == 1


def test_schema_has_no_refs():
    for model in (ExtractionResult, Assessment):
        assert "$ref" not in str(json_schema(model))


def _item(ref, quote, page, **kw):
    base = {"ref": ref, "same_as": None, "text": f"Göra {ref}", "quote": quote, "page": page, "category": "ovrigt",
            "kind": "atgard", "specificity": 3, "is_red_line": False, "related_to": []}
    return {**base, **kw}


def test_extract_merges_splits_links_and_rejects(sd_pages):
    pg = [i for i, p in enumerate(sd_pages) if len(p.split()) > 120][:2]
    q1 = " ".join(sd_pages[pg[0]].split()[10:30])
    q2 = " ".join(sd_pages[pg[1]].split()[40:60])
    chunk1 = {"promises": [
        _item("n1", q1, pg[0] + 1, text="Sänka elskatten", related_to=["n2"]),
        _item("n2", q1, pg[0] + 1, text="Pausa effektavgifterna"),          # uppdelad mening, samma citat
        _item("n3", "Detta står inte i manifestet över huvud taget, inte ett enda ord", 1),
    ]}
    chunk2 = {"promises": [
        _item("n1", q2, pg[1] + 1, same_as="P1", text="Sänk skatten på el"),  # upprepning → extra citat
        _item("n2", q2, pg[1] + 1, text="Göra något nytt", related_to=["P2"]),
    ]}
    prov = FakeProvider(responses=[chunk1, chunk2])
    pages = sd_pages
    from infriat import extract as ex
    real_chunk = ex.chunk_pages
    ex.chunk_pages = lambda pages, max_words: real_chunk(pages, 10**6)[:1] * 2   # två bitar
    try:
        out = ex.extract_manifest(prov, pages, party_name="SD", party_abbr="SD", year=2026, log=lambda *_: None)
    finally:
        ex.chunk_pages = real_chunk
    st = out.stats()
    assert st["godkanda"] == 3 and st["sammanslagna"] == 1 and st["nekade"] == 1
    p1 = out.promises[0]
    assert len(p1.quotes) == 2 and "P2" in p1.related
    assert "P2" in out.promises[2].related and st["uppdelade"] == 2
    assert "P1 [s." in prov.calls[1]["user"]           # andra biten ser redan hittade löften


def test_mandate_text():
    text, strongest = mandate_text("SD", PERIODS, date(2022, 9, 26), date(2026, 9, 13))
    assert strongest == "stödparti" and "Kristersson I" in text
    _, s = mandate_text("C", PERIODS, date(2022, 9, 26), date(2026, 9, 13))
    assert s == "opposition"
    _, s = mandate_text("C", PERIODS, date(2026, 9, 28), date(2030, 9, 8))
    assert s == "regeringsparti"


def test_broken_not_allowed_for_opposition(monkeypatch):
    monkeypatch.setattr("infriat.riksdagen.search", lambda *a, **k: [])
    prov = FakeProvider(responses=[{"status": "brutet", "confidence": "medel", "explanation": "x", "tldr": "y",
                                    "sources": [{"url": "https://riksdagen.se/a"}]}])
    promise = {"election_year": 2022, "party_abbr": "V", "party_name": "Vänsterpartiet", "text": "Höja a-kassan",
               "quote": "höja a-kassan", "page": 3}
    out = assess_promise(prov, promise, PERIODS, as_of=date(2026, 9, 13))
    assert out.assessment.status == "ej-infriat"


def test_parse_json_variants():
    assert parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json('Här är svaret: {"a": [1, 2]} hoppas det hjälper') == {"a": [1, 2]}


def test_rejection_buckets(sd_pages):
    from infriat.verify import bucket
    page = next(i for i, p in enumerate(sd_pages) if len(p.split()) > 80)
    words = sd_pages[page].split()[10:30]
    near = " ".join(words[:9] + ["absolut"] + words[9:])
    m = locate(near, sd_pages)
    assert m.snippet and bucket(m.score) in ("nara", "omformulerat") or m.verified
    m2 = locate("Vi lovar att bygga en bro till månen före år 2030 och ge alla gratis glass", sd_pages)
    assert bucket(m2.score) == "paahittat"


def test_upgrade_umbrella_conditions_and_multipart(sd_pages):
    from infriat import extract as ex
    pg = [i for i, p in enumerate(sd_pages) if len(p.split()) > 120][:2]
    w1, w2 = sd_pages[pg[0]].split(), sd_pages[pg[1]].split()
    q_broad = " ".join(w1[5:20])
    q_concrete = " ".join(w2[10:30])
    q_multi = " ".join(w1[40:52]) + " [...] " + " ".join(w1[60:75])
    chunk1 = {"promises": [
        _item("n1", q_broad, pg[0] + 1, text="Öka antalet poliser", specificity=2),
        _item("n2", q_multi, pg[0] + 1, text="Bredare åtgärd", specificity=2),
    ]}
    chunk2 = {"promises": [
        _item("n1", q_concrete, pg[1] + 1, same_as="P1", text="Anställa 2 000 fler poliser till 2030",
              specificity=5, conditions="till 2030"),
        _item("n2", " ".join(w2[40:60]), pg[1] + 1, text="Återöppna poliskontor", part_of="P1", specificity=4),
    ]}
    prov = FakeProvider(responses=[chunk1, chunk2])
    real = ex.chunk_pages
    ex.chunk_pages = lambda pages, max_words: real(pages, 10**6)[:1] * 2
    try:
        out = ex.extract_manifest(prov, sd_pages, party_name="SD", party_abbr="SD", year=2026, log=lambda *_: None)
    finally:
        ex.chunk_pages = real
    p1 = out.promises[0]
    assert p1.upgraded and p1.promise.specificity == 5 and p1.promise.conditions == "till 2030"
    assert p1.quotes[0].quote == q_concrete and len(p1.quotes) == 2          # konkreta citatet blir huvudcitat
    assert p1.is_umbrella and "P3" in p1.children and "P1" in out.promises[2].parents
    assert len(out.promises[1].quotes) == 2                                   # [...] blir två citat
    st = out.stats()
    assert st["paraply"] == 1 and st["konkreta"] == 2 and st["uppgraderade"] == 1 and st["nekade"] == 0


def _fake_rows():
    rows = []
    tido = {"infriat": 150, "delvis-infriat": 130, "pagaende": 90, "ej-infriat": 27, "brutet": 11}
    i = 0
    for st, n in tido.items():
        for k in range(n):
            rows.append({"id": f"id{i}", "party": ["M", "KD", "L", "SD"][k % 4], "text": "t", "quote": "q",
                         "page": 1, "v1_status": st, "v1_explanation": "e"})
            i += 1
    for p in ["C", "MP", "S", "V"]:
        for k in range(50):
            rows.append({"id": f"id{i}", "party": p, "text": "t", "quote": "q", "page": 2,
                         "v1_status": None, "v1_explanation": None})
            i += 1
    return rows


def test_label_sample_balanced_and_reproducible():
    from collections import Counter

    from infriat.labels import pick_sample
    rows = _fake_rows()
    s = pick_sample(rows, 40, seed=1)
    assert len(s) == 40 and len({r["id"] for r in s}) == 40
    assert s == pick_sample(rows, 40, seed=1) == pick_sample(list(reversed(rows)), 40, seed=1)
    st = Counter(r["v1_status"] for r in s)
    assert st[None] == 8 and all(st[k] in (6, 7) for k in ["infriat", "delvis-infriat", "pagaende", "ej-infriat", "brutet"])
    assert set(r["party"] for r in s) == {"M", "KD", "L", "SD", "C", "MP", "S", "V"}


def test_label_sample_small_bucket_gives_quota_away():
    from infriat.labels import pick_sample
    rows = [r for r in _fake_rows() if r["v1_status"] != "brutet"][:300]
    rows += [{"id": "b1", "party": "M", "text": "t", "quote": "q", "page": 1, "v1_status": "brutet", "v1_explanation": ""}]
    s = pick_sample(rows, 40, seed=1, opposition_share=0)
    assert len(s) == 40 and sum(r["v1_status"] == "brutet" for r in s) == 1


def test_label_roundtrip(tmp_path):
    import csv

    from infriat.labels import COLUMNS, pick_sample, read_labels, write_csv
    s = pick_sample(_fake_rows(), 5, seed=1)
    f = tmp_path / "facit.csv"
    write_csv(s, f)
    rows = list(csv.reader(open(f, encoding="utf-8")))
    st, note = COLUMNS.index("ditt_status"), COLUMNS.index("kommentar")
    rows[1][st], rows[1][note] = "Infriat ", "klart enligt prop."
    rows[2][st] = "kanske"
    rows[3][st] = "hoppa-over"
    csv.writer(open(f, "w", newline="", encoding="utf-8")).writerows(rows)
    labels, warnings = read_labels(f, "2026-09-13")
    assert labels == [{"promise_id": s[0]["id"], "status": "infriat", "as_of": "2026-09-13", "note": "klart enligt prop."}]
    assert len(warnings) == 1


def test_compare_agreement_and_kappa():
    from infriat.compare import agreement, cited_props, cohen_kappa
    preds = {"a": {"1": "infriat", "2": "brutet", "3": "pagaende"},
             "b": {"1": "delvis-infriat", "2": "brutet", "3": "pagaende"},
             "c": {"1": "infriat", "2": "ej-infriat", "3": "infriat", "4": "infriat"}}
    ag = agreement(preds)
    assert ag["n"] == 3 and ag["unanimous"] == 0
    ab = next(p for p in ag["pairs"] if (p["a"], p["b"]) == ("a", "b"))
    assert round(ab["exact"], 2) == 0.67 and ab["near"] == 1.0
    assert ag["per_promise"]["1"]["majority"] == "infriat" and ag["per_promise"]["3"]["majority"] == "pagaende"
    assert ag["vs_majority"]["a"] == 1.0
    assert cohen_kappa(["x", "y"], ["x", "y"]) == 1.0 and cohen_kappa(["x", "x"], ["x", "x"]) == 1.0
    assert cited_props("enligt prop. 2023/24:13 och Proposition 2025/26:201") == {("2023/24", 13), ("2025/26", 201)}


def test_compare_report_with_fake(monkeypatch):
    from infriat import cli, riksdagen
    from infriat.schemas import Assessment, SourceRef
    monkeypatch.setattr(riksdagen, "prop_exists", lambda rm, nr: nr == 13)
    A = lambda st, expl="": Assessment(status=st, confidence="hog", explanation=expl or "x", tldr="t",
                                       sources=[SourceRef(url="https://www.riksdagen.se/x")])
    rows = [{"id": "1", "text": "Sänkt skatt på pension"}, {"id": "2", "text": "Fler poliser"}]
    res = {"gemini:g": {"1": A("infriat", "prop. 2023/24:13"), "2": A("pagaende")},
           "deepseek:d": {"1": A("infriat", "prop. 2023/24:999"), "2": A("delvis-infriat")}}
    rep = cli.compare_report(rows, res, {"gemini:g": 0.01, "deepseek:d": None})
    assert "alla eniga om 1" in rep and "2023/24:999" in rep and "Fler poliser" in rep


def test_find_key_and_shape():
    from infriat.llm import find_key, shape
    raw = {"candidates": [{"content": {"parts": [{"text": "hemligt"}]},
                           "groundingMetadata": {"webSearchQueries": ["a", "b"]}}]}
    assert find_key(raw, "webSearchQueries") == ["a", "b"]
    assert "hemligt" not in str(shape(raw))


def test_gemini_two_step_search(monkeypatch):
    from infriat import llm
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    calls = []

    def fake_post(url, *, headers, body, **kw):
        calls.append(body)
        if "tools" in body:
            return {"candidates": [{"content": {"parts": [{"text": "- 2025-05-12: rotavdraget höjt"}]},
                                    "groundingMetadata": {"webSearchQueries": ["rot"], "groundingChunks": [
                                        {"web": {"uri": "https://riksdagen.se/a", "title": "A"}}]}}],
                    "usageMetadata": {"promptTokenCount": 10, "toolUsePromptTokenCount": 50, "candidatesTokenCount": 5}}
        assert "rotavdraget höjt" in body["contents"][0]["parts"][0]["text"]
        return {"candidates": [{"content": {"parts": [{"text": '{"status": "infriat"}'}]}}],
                "usageMetadata": {"promptTokenCount": 20, "candidatesTokenCount": 5}}

    monkeypatch.setattr(llm, "_post", fake_post)
    res = llm.GeminiProvider("gemini-3.1-flash-lite").generate(system="s", user="u", schema={"type": "object"}, search=True)
    assert res.data == {"status": "infriat"} and len(calls) == 2 and "tools" not in calls[1]
    assert res.citations[0]["url"] == "https://riksdagen.se/a"
    assert res.usage.search_requests == 1 and res.usage.input_tokens == 80


def test_pick_balanced_includes_forced():
    from collections import Counter

    from infriat.labels import pick_balanced
    rows = [{"id": f"{p}{i}", "party": p, "kind": ["atgard", "utfall", "riktning"][i % 3]}
            for p in ["S", "M", "SD", "C", "V", "KD", "MP", "L"] for i in range(30)]
    s = pick_balanced(rows, 40, seed=1, include=["KD7", "L3"])
    ids = {r["id"] for r in s}
    assert len(s) == 40 and {"KD7", "L3"} <= ids
    assert set(Counter(r["party"] for r in s).values()) == {5}


def test_parse_json_robust():
    from infriat.llm import parse_json
    schema = '{"type": "object", "properties": {"status": {"type": "string"}}}'
    assert parse_json('Schema: ' + schema + ' Svar: {"status": "infriat"}') == {"status": "infriat"}
    assert parse_json('{"status": "a"}\n{"status": "b"}') == {"status": "b"}
    assert parse_json('Text [1] före\n```json\n{"status": "x", "sources": [{"url": "u"}]}\n```') == {"status": "x", "sources": [{"url": "u"}]}


def test_parse_json_ignores_footnotes():
    from infriat.llm import parse_json
    assert parse_json("{\"status\": \"a\"} enligt källa [2]") == {"status": "a"}
    assert parse_json("[{\"a\": 1}]") == [{"a": 1}]


def test_final_assessment_pagaende_rules(monkeypatch):
    monkeypatch.setattr("infriat.riksdagen.search", lambda *a, **k: [])
    resp = {"status": "pagaende", "confidence": "medel", "explanation": "x", "tldr": "y", "sources": []}
    promise = {"election_year": 2022, "party_abbr": "L", "party_name": "Liberalerna", "text": "Gör skolvalet obligatoriskt",
               "quote": "obligatoriskt skolval", "page": 3, "kind": "atgard"}
    opp = {**promise, "party_abbr": "V", "party_name": "Vänsterpartiet"}
    prov = FakeProvider(responses=[resp])
    out = assess_promise(prov, opp, PERIODS, as_of=date(2026, 9, 13))
    assert out.assessment.status == "ej-infriat"  # V i opposition efter valet, ingen horisont
    assert "BOKSLUT" in prov.calls[-1]["user"] and "Löftets art: åtgärd" in prov.calls[-1]["user"]
    # L sitter kvar i regeringen efter valet: pågående tillåts om ett konkret förslag finns
    out = assess_promise(FakeProvider(responses=[dict(resp)]), promise, PERIODS, as_of=date(2026, 9, 13))
    assert out.assessment.status == "pagaende"
    # (next_role beräknas mot dagens datum; Kristersson II tillträdde 2026-12-04)
    from infriat.assess import next_role, horizon_after
    assert next_role("L", PERIODS, date(2026, 9, 13), date(2027, 1, 1)) == "regeringsparti"
    assert next_role("V", PERIODS, date(2026, 9, 13), date(2027, 1, 1)) == "opposition"
    assert next_role("L", PERIODS, date(2026, 9, 13), date(2026, 10, 1)) is None
    assert horizon_after({"text": "Nettonoll till 2045"}, date(2026, 9, 13)) == 2045
    assert horizon_after({"text": "Fler poliser 2024"}, date(2026, 9, 13)) is None
    prov = FakeProvider(responses=[dict(resp)])
    out = assess_promise(prov, promise, PERIODS, as_of=date(2025, 1, 1))
    assert out.assessment.status == "pagaende" and "BOKSLUT" not in prov.calls[-1]["user"]


def test_search_many_merges_and_ranks(monkeypatch):
    from infriat import riksdagen
    db = {
        "straffbarhetsålder": [{"dok_id": "P1", "typ": "prop", "rm": "2025/26", "beteckning": "293", "titel": "t", "datum": "2026-07-01"}],
        "unga lagöverträdare": [{"dok_id": "P1", "typ": "prop", "rm": "2025/26", "beteckning": "293", "titel": "t", "datum": "2026-07-01"},
                                {"dok_id": "S1", "typ": "sou", "rm": "2024/25", "beteckning": "1", "titel": "u", "datum": "2025-01-01"}],
        "straffmyndighetsåldern sänka": [],
    }
    monkeypatch.setattr(riksdagen, "search", lambda q, *a, **k: db.get(q, []))
    docs = riksdagen.search_many(["straffmyndighetsåldern sänka", "straffbarhetsålder", "unga lagöverträdare", "unga lagöverträdare"],
                                 date(2022, 9, 26), date(2026, 9, 13))
    assert [d["dok_id"] for d in docs] == ["P1", "S1"]


def test_assess_uses_model_queries(monkeypatch):
    seen = []
    monkeypatch.setattr("infriat.riksdagen.search", lambda q, *a, **k: seen.append(q) or [])
    prov = FakeProvider(responses=[{"status": "infriat", "confidence": "hog", "explanation": "x", "tldr": "y", "sources": []}])
    promise = {"election_year": 2022, "party_abbr": "SD", "party_name": "Sverigedemokraterna",
               "text": "Sänka straffmyndighetsåldern", "quote": "sänka straffmyndighetsåldern", "page": 1}
    out = assess_promise(prov, promise, PERIODS, as_of=date(2026, 9, 13))
    assert out.assessment.status == "infriat" and "testfraga" in seen


def _resp(status, conf="medel", url="https://riksdagen.se/a"):
    return {"status": status, "confidence": conf, "explanation": f"e {status}", "tldr": "t", "sources": [{"url": url}]}


def test_judge_not_called_when_runs_agree(monkeypatch):
    from infriat.assess import assess_with_judge
    monkeypatch.setattr("infriat.riksdagen.search", lambda *a, **k: [])
    prov = FakeProvider(responses=[_resp("infriat", "medel", "https://a"), _resp("infriat", "hog", "https://b")])
    promise = {"election_year": 2022, "party_abbr": "M", "party_name": "Moderaterna", "text": "x", "quote": "x", "page": 1}
    out = assess_with_judge(prov, promise, PERIODS, as_of=date(2026, 9, 13))
    assert out.assessment.status == "infriat" and out.assessment.confidence == "hog"
    assert out.votes == ["infriat", "infriat"] and not out.judged
    assert {s.url for s in out.assessment.sources} == {"https://a", "https://b"}
    assert not any("DOMARE" in c["system"] for c in prov.calls)


def test_judge_decides_on_disagreement(monkeypatch):
    from infriat.assess import assess_with_judge
    monkeypatch.setattr("infriat.riksdagen.search", lambda *a, **k: [])
    prov = FakeProvider(responses=[_resp("ej-infriat"), _resp("infriat", url="https://prop"), _resp("delvis-infriat")])
    promise = {"election_year": 2022, "party_abbr": "M", "party_name": "Moderaterna", "text": "x", "quote": "x", "page": 1}
    out = assess_with_judge(prov, promise, PERIODS, as_of=date(2026, 9, 13))
    assert out.judged and out.votes == ["ej-infriat", "infriat"] and out.assessment.status == "delvis-infriat"
    judge_call = prov.calls[-1]
    assert "DOMARE" in judge_call["system"] and "BEDÖMNING 2: infriat" in judge_call["user"] and "https://prop" in judge_call["user"]


def test_riksdagen_summary_in_prompt():
    from infriat import riksdagen
    d = {"notis": "<p>Riksdagen sa ja till   förslaget.</p>"}
    assert riksdagen._summary(d) == "Riksdagen sa ja till förslaget."
    txt = riksdagen.format_docs([{"typ": "bet", "rm": "2025/26", "beteckning": "JuU1", "datum": "2026-01-01",
                                  "titel": "T", "url": "u", "summary": "Riksdagen sa ja."}])
    assert "Sammanfattning: Riksdagen sa ja." in txt
    assert riksdagen._summary({"summary": "Prop. 1 Regeringen överlämnar denna proposition till riksdagen."}) == ""


def test_public_text_removes_labels():
    from infriat.assess import public_text
    assert public_text("Löftet är av typen status_quo och blev delvis-infriat.") == "Löftet är av typen bevara och blev delvis infriat."
