"""Shared configuration, paths, and HTTP constants."""

from __future__ import annotations

import os
from pathlib import Path
from zoneinfo import ZoneInfo

DATA_DIR = Path("data")
OFFICIAL_KO_PATH = DATA_DIR / "official_ko_list.json"
OFFERS_CACHE_PATH = DATA_DIR / "offers_cache.json"
EXTRACTIONS_CACHE_PATH = DATA_DIR / "extractions_cache.json"
GEOMETRIES_CACHE_PATH = DATA_DIR / "geometries_cache.json"

API_SCHEMA_VERSION = 1
API_V1_DIR = Path("api/v1")
API_META_PATH = API_V1_DIR / "meta.json"
API_OFFERS_PATH = API_V1_DIR / "offers.json"
API_PARCELS_GEOJSON_PATH = API_V1_DIR / "parcels.geojson"

RSS_URL = (
    "https://e-uprava.gov.si/rss/?generatorName=oglasnaDeska"
    "&siteRoot=%2Fsi%2Fe-uprava%2Foglasnadeska"
)
EUPRAVA_BASE_URL = "https://e-uprava.gov.si"
GURS_PARCELS_URL = (
    "https://ipi.eprostor.gov.si/wfs-si-gurs-kn/ogc/features/"
    "collections/SI.GURS.KN:PARCELE/items"
)

# *.gov.si reverse proxies return HTTP 407 for default script User-Agents.
BROWSER_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "sl-SI,sl;q=0.9,en;q=0.8",
}

DEFAULT_GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
DEFAULT_GEMINI_RPM = float(os.getenv("GEMINI_RPM", "10"))
MAX_INLINE_PDF_BYTES = 19 * 1024 * 1024  # Gemini inline Part limit is 20 MB

LJUBLJANA_TZ = ZoneInfo("Europe/Ljubljana")
CACHE_RETENTION_DAYS = 1
GURS_NOT_FOUND_RETRY_DAYS = 14
GURS_BATCH_SIZE = 25
