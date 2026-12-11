# Plan: Infriat v2 ersätter v1

Målet är att v2 helt ersätter den gamla Lovable-versionen på infriat.se. Ordningen är nerifrån och upp:
data och pipeline först, utvärdering av modeller, sedan ny frontend, sist byte av domän.
Sidan får ligga nere under bytet.

## Steg

### 1. Datagrund ✅ (10 dec 2026)
- [x] Eget Supabase-projekt `infriat` (eu-north-1) i Elis privata organisation
- [x] Ny datamodell (se CLAUDE.md), v1-data migrerad: 1 097 löften och 420 bedömningar från 2022, ogranskade
- [x] Manifest 2022 (från v1) och 2026 (SND Vi Vill) i `data/manifests/`; C 2022 OCR:ad

### 2. Extraktion ✅ (10 dec 2026)
- [x] Pipeline i Python med utbytbart modellager, citatkontroll och körningslogg
- [x] Alla åtta manifest 2026 extraherade med `gemini-3.1-flash-lite`, prompt `extract-v4.x`:
      C 422, M 243, L 229, S 209, KD 125, MP 94, SD 56, V 27 = 1 405 löften, 16 nekade citat, 0 påhittade
- [ ] Granska V (bara 27 löften på ~1 900 ord): stickprov mot manifestet
- [ ] Paraplylöften länkas sällan till sina konkreta delar (`preciseras_av`). Pröva ett avgränsat
      länkningssteg per parti som bara får föreslå länkar och sammanslagningar, aldrig ta bort löften
- [ ] ~2 % dubbletter kvar på intilliggande sidor (t.ex. C: elbilspremie s. 25/27, FN-toppmöte s. 25/26)
- [x] Extrahera 2022 med v2 (körning 29802ca4, `--eval`): 1 299 löften, 4 avvisade citat, $0,35
- [ ] Jämför 2022-extraktionen mot v1 (v1-citat: 93 % ordagranna, 30 % fel sidnummer)
- [ ] Rensa bort äldre testkörningar av C och M (`runs` med `is_eval`) när slutversionen är vald

### 3. Facit och utvärdering av bedömningar (nästa)
- [x] Urval av 40 löften från 2022 (`infriat label-sheet`, frö 2026): 32 Tidölöften jämnt över v1-status
      (6–7 vardera, även `brutet`) och partier, plus 8 oppositionslöften (C, MP, S, V; 2 var) som v1 aldrig
      bedömde. Lagt i Google Kalkylark ”Infriat – facit 2022 (40 löften)” med rullista för status
- [~] Handfacit lagt på is (Elis: inget entydigt facit finns, och han är inte statsvetare).
      Arket finns kvar om vi vill granska de oeniga fallen senare
- [x] `infriat compare-assess` provkörd på 5 och körd på 40 v2-löften från 2022 (`--run`, `--include`
      för de tre fall som var oeniga i provkörningen, i både v1- och v2-formulering). Körning 48648904215:
      Gemini $1,44 (237 sökningar, generös: 12 infriat), DeepSeek ören (85 % primärkällor, närmast
      majoriteten), Claude Haiku $1,53 (mest avvikande, 3 svar gick inte att tolka – rättat i `parse_json`).
      Kappa 0,34–0,54. Inga påhittade propositioner. Stickprov på oeniga fall: varje modell har fel åt
      sitt håll, och samma löfte i v1- och v2-formulering kan få olika status av samma modell
- [x] Gemini söker bara om research-anropet saknar systemprompt (tvåstegsanrop i `GeminiProvider`);
      sökträffarna sparas som källor med riktig adress i stället för Googles omdirigeringslänk
- [x] Bokslut efter valdagen (`assess-v4.2`): `pagaende` spärras, utom när löftet har en tidshorisont efter
      perioden (t.ex. 2030) eller partiet sitter kvar vid makten efter valet och ett konkret förslag låg på
      bordet. Regler för utfalls- och status quo-löften. Kristersson II: M, C, KD, L med stöd av SD
- [x] Domarsteg (`assess --runs 2`, standard): två oberoende körningar per löfte; vid oenighet avgör ett
      tredje anrop som ser båda motiveringarna och källorna. Rösterna sparas i `assessments.votes`,
      `assessments.judged` markerar domarfall
- [ ] Sortera granskningskön efter domarfall och säkerhet
- [ ] Välj modell per steg efter träffsäkerhet per krona
- [ ] Bedöm alla 2022-löften (slutbedömning, mandatperioden är slut) och publicera efter granskning

### Idéer (inte påbörjade, håll oss till 2022 och 2026 tills vidare)
- **Regeringens löften som eget läge.** Wikipedia har ett avsnitt med regeringens löften och uppföljning
  under sidan för varje regering (t.ex. sv.wikipedia.org/wiki/Regeringen_Kristersson_I). Det är det närmaste
  ett oberoende facit som finns, men det gäller regeringens löften (Tidöavtalet m.m.), inte manifesten.
  Wikipedia nås inte från Claudes molnmiljö; hämta via GitHub Actions.
- **Grad av genomförande.** Låt modellen dela upp löftet i delar med status per del ("1 av 2 delar
  genomförda") i stället för en självskattad siffra 0–100, som språkmodeller sätter ostabilt. Kan göra
  gränsen delvis/ej infriat tydligare och visas på sajten.
- **Från vallöfte till regeringspolitik.** Matcha regeringens löften mot partiernas manifest före valet
  (oberoende av status, ren matchning, ett löfte kan matcha flera partier). Visar vilka löften som fördes
  över och vilka som ströks, och kan ritas som ett flödesdiagram (Sankey) över vilka partier som fick mest
  inflytande efter valet.

### 4. Granskning och publicering
- [ ] Enkelt granskningsflöde för Elis: lista ogranskade bedömningar, godkänn/avvisa (`review`)
- [ ] Publicera valda extraktionskörningar (`published = true`)
- [ ] Återkommande uppdatering: schemalägg `assess --where oldest --limit 25` i arbetsflödet
      (raden `schedule` är förberedd) och hoppa över slutgiltiga statusar

### 5. Ny frontend
- [ ] Design i Claude Design
- [ ] Statiskt genererade sidor (SSG) som läser från Supabase vid bygget; en sida per löfte med riktig HTML
      för botar och delningsförhandsvisningar (ingen Cloudflare Worker)
- [ ] PDF-visare (pdf.js) som öppnar rätt sida och markerar citatet: `#page=N&search=…&phrase=true`
- [ ] Visa paraplylöften med sina konkreta delar, villkor och alla citat

### 6. Byte
- [ ] Hosting (GitHub Pages eller Cloudflare Pages), peka om infriat.se
- [ ] Slå ihop `v2` till `main`, ta bort `src/`, `supabase/functions/` och `cloudflare-worker/` från v1
- [ ] Stäng Lovable-projektet

### Senare
- Löften från andra källor än manifest (partiledardebatter, intervjuer). Exempel: C:s löfte om SD:s
  inflytande stod inte i manifestet 2026.
- Röda linjer som egen vy.
- Lögndetektor för politiker generellt: bara solklara, lätt verifierbara påståenden mot primärdata,
  resten bakom ett röstsystem.
- Egen lokal modell.

## Beslut

| Datum | Beslut | Varför |
|---|---|---|
| 2026-12-09 | Bygg om nerifrån och upp i stället för att flytta v1 | v1:s promptar var byggda för äldre modeller och ovetenskapliga |
| 2026-12-09 | Utbytbart modellager och utvärdering mot facit | Välj modell på mätbar träffsäkerhet, inte känsla |
| 2026-12-09 | Ingen Cloudflare Worker; statiska sidor | Workern har strulat; statisk HTML är läsbar för botar |
| 2026-12-10 | Pipeline i Python i GitHub Actions, inte edge functions | Lättare att testa; Elis är hemma i Python |
| 2026-12-10 | Citat måste stå ordagrant i PDF:en | Spärr mot påhittade löften; motverkar AI:ns dåliga rykte |
| 2026-12-10 | `utreds` → `pagaende`; ny status `ej-verifierbar` | Täcker mer än utredningar; vaga löften (t.ex. SD:s) ska inte tvingas in i ja/nej |
| 2026-12-10 | Bitar à 1 200 ord i en passage som ser redan hittade löften | Större bitar gav en tredjedel så många löften; separata efterpass ger inte alltid bättre resultat |
| 2026-12-10 | Ett åtagande per post; upprepningar = ett löfte med flera citat | Varje post ska kunna bedömas för sig och räknas en gång |
| 2026-12-10 | `pdftotext -raw` per sida | Tvåspaltiga manifest (M) blandades ihop |
| 2026-12-10 | Facitet blandar statusar jämnt och tar med oppositionen | Annars mäts bara den vanligaste statusen, och regeln om `brutet` prövas aldrig |
| 2026-12-10 | Jämför modeller mot varandra i stället för mot handfacit | Inget entydigt facit finns för nyanserade löften; oenighet pekar ut de svåra fallen, och påhittade beteckningar går att kontrollera mot riksdagen |
| 2026-12-10 | Sidnummer = PDF:ens fysiska sida, satt av citatkontrollen | Modellens sidnummer var ofta fel; passar en PDF-visare |
| 2026-12-11 | `brutet` = partiet vid makten gick aktivt emot löftet; overksamhet = `ej-infriat` | Sajten ligger mellan forskning och granskande journalistik: brutet är ett starkt ord och ska kräva en handling |
| 2026-12-11 | Inga verkliga fall som exempel i promptar | Exempel ur testurvalet patchar just de fallen och döljer felen i utvärderingen |
| 2026-12-11 | `brutet` kräver dokumentation: drivit det motsatta, skrivit under avtal/budget som stryker löftet, eller övergett det offentligt | Det som sägs i förhandlingar syns inte; ansvarigt statsråd utan åtgärd nämns i förklaringen men ger ej-infriat |
| 2026-12-11 | Ett oppositionslöfte räknas som infriat om det lovade blev verklighet, oavsett vem som beslutade | Domaren tolkade regeln om "annat syfte" som "annat upphov" och gav oppositionen ej-infriat för genomförda beslut |
| 2026-12-11 | Motiveringar skrivs för allmänheten: inga interna etiketter, inga hänvisningar till regler eller andra bedömningar | Läsaren ska förstå texten utan att känna till systemet; domarens resonemang sparas internt i `judge_note` |
| 2026-12-11 | Bedömning: två oberoende DeepSeek-körningar, domare vid oenighet | Svaren varierar 20–30 % mellan körningar (olika sökträffar); domaren ser båda körningarnas underlag |
