# Ponudbe za kmetijska zemljišča

Samodejno posodobljen pregled aktivnih ponudb za prodajo in zakup kmetijskih zemljišč iz [e-Uprava oglasne deske](https://e-uprava.gov.si/si/e-uprava/oglasnadeska.html).

- **Live:** https://kmetijska-zemljisca.datatart.com

## Arhitektura

1. **Scraper (`src/kmetijska/scraper.py`)**: prebere e-Uprava RSS feed in **inkrementalno** (vzpor. `httpx`) prenese samo nove/nepopolne podrobnosti objav z brskalniškimi HTTP glavami (prepreči HTTP 407 na `*.gov.si`).
2. **Gemini ekstrakcija (`src/kmetijska/extractor.py`)**: pošlje nove skenirane PDF-je neposredno v **Gemini 3.5 Flash-Lite** s strogim Pydantic JSON schema (`OfferPdfExtraction`) – brez Tesseracta in krhkih regexov. Vključuje omejevanje hitrosti za brezplačni paket (`--rpm 10`), samodejno ustavitev ob dnevni kvoti ter kontrolne točke (`data/extractions_cache.json`).
3. **GURS kataster (`src/kmetijska/gurs.py`)**: skupinske (`KO_ID = ... AND ST_PARCELE IN (...)`) poizvedbe na uradni GURS OGC Features API, ki potrdijo parcele, dodajo uradno površino (`POVRSINA`) in zaokrožene GeoJSON poligone ter centroide.
4. **Publisher (`src/kmetijska/publisher.py`)**: zgradi verzionirane statične API datoteke v `api/v1/` (`meta.json`, `offers.json`, `parcels.geojson`) za spletno stran in mobilno aplikacijo **mojgrunt.si** ter počisti potekle vnose (>1 dan po poteku) iz cache datotek.
5. **Frontend (`index.html`, `assets/`)**: statična stran brez build koraka – tabela z razvrščanjem, filtri (UE, vrsta, cena, površina, *skrij kupec znan*, iskanje) ter interaktivni zemljevid Slovenije s slojem **GURS Ortofoto (DOF025)** in *lazy* nalaganjem poligonov.

## Mobilni / javni API (`api/v1`)

Statične datoteke s CORS (`*`), `ETag` in `gzip` kompresijo (primerno za `mojgrunt.si`):

- **Meta / sinhronizacija:** `https://kmetijska-zemljisca.datatart.com/api/v1/meta.json` (`schema_version`, `generated_at`, `data_hash`, `stats`, `endpoints`)
- **Seznam ponudb (brez poligonov):** `https://kmetijska-zemljisca.datatart.com/api/v1/offers.json` (eksplicitna `lat`, `lng`, `bbox` `[min_lng, min_lat, max_lng, max_lat]`, parcele s `key` in uradnim GURS `eid`)
- **Poligoni parcel (RFC 7946 GeoJSON):** `https://kmetijska-zemljisca.datatart.com/api/v1/parcels.geojson` (`FeatureCollection` za MapLibre / MapKit / Google Maps / Leaflet; povezava prek `properties.parcel_key` = `parcel.key` ali `properties.offer_id`)

Priporočen tok na mobilnih napravah: najprej preverite `meta.json` (`data_hash` ali `ETag`), šele ob spremembi prenesite `offers.json` ter po potrebi `parcels.geojson`.

## Nastavitev `GEMINI_API_KEY`

1. Ustvarite API ključ na [Google AI Studio](https://aistudio.google.com/apikey).
2. Dodajte ga kot repository secret na GitHubu:
   - UI: **Settings → Secrets and variables → Actions → New repository secret** (`GEMINI_API_KEY`)
   - ali prek CLI: `gh secret set GEMINI_API_KEY`
3. Dnevni cron teče z `max_extract=100` in `--rpm 10` (varno znotraj brezplačnega paketa). Za hitrejši ročni *backfill* zaženite workflow (**Actions → Update Dashboard → Run workflow**) z npr. `max_extract=250`, `rpm=12`.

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
