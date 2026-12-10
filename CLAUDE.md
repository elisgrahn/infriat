# CLAUDE.md

Instruktioner för Claude (Claude Code och chatt) i det här repot. Svara på svenska.

## Läget

Infriat ([infriat.se](https://infriat.se)) följer upp svenska partiers vallöften. Det öppna,
icke-kommersiella verktyget (AGPLv3) byggs om från grunden på grenen **`v2`**:

- **Klart:** ny datamodell i egen Supabase, Python-pipeline som extraherar löften ur valmanifest,
  alla åtta manifest för 2026 extraherade (opublicerade).
- **Pågår härnäst:** facit och utvärdering av statusbedömningar. Se **`PLAN.md`** för stegen och
  besluten bakom dem. Läs den först.
- **Gammalt:** `src/`, `supabase/functions/` och `roadmap.md` hör till v1 (byggd i Lovable). De ska
  ersättas, inte byggas vidare på.

## Arbetssätt med Elis

- Driv arbetet själv. Dra bara in Elis för sådant bara han kan göra (nycklar, godkännanden,
  betalning) och säg då exakt vad han ska göra eller skriva.
- Testa på ett fall först (helst det svåraste, t.ex. största manifestet), granska utdata mot källan,
  rätta och kör om, sedan ett andra fall innan allt körs. Redovisa före/efter-siffror och kostnad.
- Inget som kostar pengar utan att Elis sagt ja. Budget: förbetalt saldo i Google AI Studio,
  tänkt tak 50–100 kr/månad.
- Förklara nya facktermer kort första gången.

## Struktur (v2)

```
pipeline/            Python-pipeline (paketet infriat)
  infriat/llm.py       utbytbart lager mot modeller: "gemini:…", "deepseek:…", "anthropic:…"
  infriat/manifest.py  PDF → sidtext (pdftotext -raw/vanlig per sida, OCR-fil om den finns,
                       rensning av sidhuvuden och sidnummer) och uppdelning i bitar à 1 200 ord
  infriat/verify.py    citatkontroll mot PDF-texten (ordagrant efter normalisering, ≥ 92 % likhet)
  infriat/extract.py   manifest → löften (en passage, ser redan hittade löften, slår ihop upprepningar)
  infriat/assess.py    statusbedömning med riksdagens öppna data som primärkällor
  infriat/prompts.py   versionerade promptar (höj versionen vid varje ändring)
  infriat/cli.py       kommandon: extract, assess, eval-extract, eval-assess, verify-quotes,
                       label-sheet, label-import
  tests/               pytest (kör alltid före commit)
data/manifests/{år}/{parti}.pdf   manifest; c.ocr.txt för inskannade C 2022
.github/workflows/pipeline.yml   kör pipelinen i GitHub Actions (arbetsflödet ligger på main, checkar ut v2)
```

## Köra

```bash
cd pipeline && pip install -e ".[dev]" && pytest -q      # kräver poppler-utils
# Mot databasen (kräver SUPABASE_SERVICE_ROLE_KEY och GEMINI_API_KEY i miljön):
infriat extract --year 2026 --party C --write --eval --out ut
# Eller i GitHub Actions (hemligheterna finns där):
gh workflow run pipeline.yml -R elisgrahn/infriat --ref main -f args="extract --year 2026 --party C --write --eval --out ut"
gh run watch -R elisgrahn/infriat
```

`--eval` sparar löften opublicerade. Varje körning loggas i tabellen `runs` med modell,
promptversion, tokens, kostnad och statistik (`runs.stats`).

## Datamodell (Supabase-projekt `infriat`, ref `beuinjdihzssffxggzio`, eu-north-1)

- `parties`, `elections`, `government_periods` (partiförkortningar i `governing`/`support`)
- `manifests` (källa SND Vi Vill för 2026, sha256, sidantal)
- `promises`: `text` (kort, verb i infinitiv), `quote` (huvudcitat), `page` (PDF:ens fysiska sida),
  `category`, `kind` (atgard/utfall/riktning/status_quo), `specificity` 1–5, `conditions`,
  `is_red_line`, `is_umbrella`, `published`, `extract_run_id`, `legacy_id` (v1)
- `promise_quotes`: alla ställen i manifestet där löftet står
- `promise_links`: `relaterat`, `delar_citat` (uppdelad mening), `preciseras_av` (a brett → b konkret)
- `assessments` (historik, en `is_current` per löfte, `review` måste vara `godkand` för att synas),
  `sources`, `rejected_quotes`, `runs`, `eval_labels`, vyn `eval_results`
- `legacy_*`: rå export från v1
- RLS: allt låst; publiken läser bara publicerade löften och godkända bedömningar.

### Fasta strängar
- Status: `infriat`, `delvis-infriat`, `pagaende`, `ej-infriat`, `brutet`, `ej-verifierbar`
  (`pagaende` hette `utreds` i v1)
- Kategorier: `valfard`, `halsa`, `utbildning`, `arbetsmarknad`, `migration`, `rattssakerhet`,
  `forsvar`, `klimat-miljo`, `bostad`, `demokrati`, `ekonomi`, `utrikes-eu`,
  `infrastruktur-landsbygd`, `kultur-fritid`, `ovrigt`

## Regler

- Ett löfte publiceras bara om dess citat återfinns ordagrant i manifestet.
- `brutet` betyder att partiet vid makten aktivt gått emot löftet. Att ett löfte inte blev av är `ej-infriat`.
  `brutet` får aldrig sättas för ett parti som varit i opposition hela perioden (kontrolleras i kod).
- Promptar får aldrig innehålla verkliga löften, partier eller fall som exempel, allra minst sådana ur
  utvärderingsurvalet. Det överanpassar prompten till de fallen och gör utvärderingen missvisande. Beskriv
  regler allmänt. Korrekthet går före gröna stickprov.
- Primärkällor (riksdagen.se, regeringen.se) går före nyheter i bedömningar.
- Hemligheter (service role-nyckel, API-nycklar) får aldrig hamna i koden, loggar eller chatten.
- Elis anteckningar finns i hans valv (repot `elisgrahn/valv`, sidan `Ämnen/Infriat/Infriat.md`).
