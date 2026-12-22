# Ponudbe za kmetijska zemljišča

Samodejno posodobljen pregled aktivnih ponudb za prodajo in zakup kmetijskih zemljišč iz [e-Uprava oglasne deske](https://e-uprava.gov.si/si/e-uprava/oglasnadeska.html).

- **Live:** https://kmetijska-zemljisca.datatart.com

## Arhitektura

1. **Scraper (`src/kmetijska/scraper.py`)**: prebere e-Uprava RSS feed in **inkrementalno** (vzpor. `httpx`) prenese samo nove/nepopolne podrobnosti objav z brskalniškimi HTTP glavami (prepreči HTTP 407 na `*.gov.si`).
2. **Gemini ekstrakcija (`src/kmetijska/extractor.py`)**: pošlje nove skenirane PDF-je neposredno v **Gemini 3.5 Flash-Lite** s strogim Pydantic JSON schema (`OfferPdfExtraction`) – brez Tesseracta in krhkih regexov. Izvleče vrsto ponudbe, skupno ceno, površino, status *kupec je znan*, vse parcele in KO kode ter shranjuje kontrolne točke (`data/extractions_cache.json`).
3. **GURS kataster (`src/kmetijska/gurs.py`)**: skupinske (`KO_ID = ... AND ST_PARCELE IN (...)`) poizvedbe na uradni GURS OGC Features API, ki potrdijo parcele, dodajo uradno površino (`POVRSINA`) in zaokrožene GeoJSON poligone ter centroide.
4. **Publisher (`src/kmetijska/publisher.py`)**: sestavi kompakten `data/active_offers.json` (samo aktivne ponudbe) in počisti potekle vnose iz cache datotek.
5. **Frontend (`index.html`, `assets/`)**: statična stran brez build koraka – tabela z razvrščanjem, filtri (UE, vrsta, cena, površina, *skrij kupec znan*, iskanje) ter interaktivni zemljevid Slovenije s slojem **GURS Ortofoto (DOF025)**.

## Nastavitev `GEMINI_API_KEY`

1. Ustvarite API ključ na [Google AI Studio](https://aistudio.google.com/apikey).
2. Dodajte ga kot repository secret na GitHubu:
   - UI: **Settings → Secrets and variables → Actions → New repository secret** (`GEMINI_API_KEY`)
   - ali prek CLI: `gh secret set GEMINI_API_KEY`
3. Za enkraten začetni *backfill* vseh aktivnih PDF-jev zaženite workflow ročno (**Actions → Update Dashboard → Run workflow**) z `max_extract=700`.

## Lokalni razvoj

```bash
uv sync
cp .env.example .env  # ali nastavite GEMINI_API_KEY v .env

uv run kmetijska scrape
uv run kmetijska extract --max-extract 10
uv run kmetijska geometries
uv run kmetijska publish

# ali celoten pipeline naenkrat:
uv run kmetijska run --max-extract 10
```

Testi in lint:

```bash
uv run pytest -v
uv run ruff check src tests
```
