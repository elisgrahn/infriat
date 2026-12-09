# Infriat v2 – pipeline

Pipelinen läser valmanifest, plockar ut vallöften och följer upp om de infrias.
Den ersätter edge functions i v1 och är byggd för att kunna mätas och bytas ut bit för bit.

## Principer

1. **Inga påhittade löften.** Varje löfte måste ha ett ordagrant citat som återfinns i PDF:en
   (`verify.py`). Annars publiceras det inte.
2. **Utbytbar modell.** Alla leverantörer anges som `leverantör:modell` och returnerar samma format
   (`llm.py`): `gemini:…`, `deepseek:…`, `anthropic:…`, `anthropic-strict:…` (sökning låst till
   riksdagen.se och regeringen.se).
3. **Primärkällor först.** Inför varje bedömning hämtas kandidatdokument från riksdagens öppna data
   (gratis), som modellen får som underlag före eventuell webbsökning.
4. **Allt spårbart.** Varje körning sparas i `runs` med modell, promptversion, tokens och kostnad.
   Bedömningar sparas som historik; en per löfte är aktuell och måste godkännas innan den visas publikt.
5. **Mätbart.** Facit (`eval_labels`) sätts av människa; `eval-assess` jämför modeller mot facit.

## Datamodell (Supabase `beuinjdihzssffxggzio`)

`parties`, `elections`, `government_periods`, `manifests`, `promises`, `assessments`, `sources`,
`runs`, `eval_labels` och vyn `eval_results`. Rådata från v1 finns kvar i `legacy_*`.

Statusar: `infriat`, `delvis-infriat`, `pagaende` (hette `utreds` i v1), `ej-infriat`, `brutet`.

## Köra

Enklast i GitHub: **Actions → Pipeline → Run workflow** och skriv argumenten.
Lokalt:

```bash
sudo apt install poppler-utils
cd pipeline && pip install -e ".[dev]" && pytest
export SUPABASE_SERVICE_ROLE_KEY=... GEMINI_API_KEY=...
infriat extract --year 2026 --write --eval --out ut     # alla 8 manifest
infriat verify-quotes --year 2022 --write                # rätta v1:s citat och sidnummer
infriat label-sheet --n 40 --out facit.csv               # underlag för handgranskning
infriat label-import facit.csv
infriat eval-assess --providers gemini:gemini-3.1-flash-lite,deepseek:deepseek-flash
infriat assess --year 2026 --where oldest --limit 25
```

## Kostnad

- Extraktion: ingen sökning, ~110 000 tokens in för alla åtta manifest 2026. Gratis på Geminis gratisnivå.
- Bedömning: Gemini 2.5 har sökning gratis upp till 500 anrop/dag på gratisnivån; Gemini 3 kräver
  betalnivå för sökning. DeepSeek tar inte betalt för sökningar, bara tokens.

## Manifestens ursprung

2026: SND Vi Vill (snd.se/sv/vivill), hämtade 2026-12-10. 2022: från v1.
Centerpartiets PDF 2022 är inskannad; texten finns i `c.ocr.txt` (tesseract, svenska).
