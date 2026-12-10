from datetime import date

import pytest

from infriat.assess import GovPeriod, assess_promise, mandate_text
from infriat.extract import extract_manifest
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


def test_extract_verifies_and_dedupes(sd_pages):
    page = next(i for i, p in enumerate(sd_pages) if len(p.split()) > 80)
    real = " ".join(sd_pages[page].split()[10:30])
    item = {"text": "Göra något", "quote": real, "page": page + 1, "category": "ovrigt", "specificity": 3,
            "is_status_quo": False, "is_red_line": False}
    fake_item = {**item, "quote": "Detta står inte i manifestet över huvud taget, inte ett enda ord av det"}
    responses = [{"promises": [item, dict(item, specificity=4), fake_item]}]
    prov = FakeProvider(responses=responses)
    out = extract_manifest(prov, sd_pages, party_name="Sverigedemokraterna", party_abbr="SD", year=2026,
                           max_words=100000, log=lambda *_: None)
    assert len(out.promises) == 1 and out.promises[0].promise.specificity == 4
    assert len(out.rejected) == 1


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
