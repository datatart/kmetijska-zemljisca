"""Batched GURS OGC Features API parcel geometry and official area enrichment."""

from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from kmetijska.config import (
    GEOMETRIES_CACHE_PATH,
    GURS_BATCH_SIZE,
    GURS_NOT_FOUND_RETRY_DAYS,
    GURS_PARCELS_URL,
    LJUBLJANA_TZ,
)
from kmetijska.http import create_http_client, get_with_retry
from kmetijska.ko import normalize_ko_code
from kmetijska.models import CachedParcelGeometry, ScrapedOffer, StoredExtraction
from kmetijska.scraper import is_offer_active

logger = logging.getLogger(__name__)

_SAFE_PARCEL_RE = re.compile(r"^\*?[A-Za-z0-9/\-]+$")


def parcel_key(ko_code: str, parcel_number: str) -> str:
    return f"{ko_code}/{parcel_number}"


def round_coords(obj: Any, decimals: int = 6) -> Any:
    """Recursively round GeoJSON coordinate floats (~11 cm precision at 6 decimals)."""
    if isinstance(obj, float):
        return round(obj, decimals)
    if isinstance(obj, int):
        return obj
    if isinstance(obj, list):
        return [round_coords(item, decimals) for item in obj]
    return obj


def _iter_lon_lat_pairs(coords: Any):
    if isinstance(coords, list):
        if (
            len(coords) >= 2
            and isinstance(coords[0], (int, float))
            and isinstance(coords[1], (int, float))
        ):
            yield float(coords[0]), float(coords[1])
        else:
            for item in coords:
                yield from _iter_lon_lat_pairs(item)


def geometry_centroid_lat_lon(geometry: dict[str, Any] | None) -> list[float] | None:
    """Compute [lat, lon] bounding-box center for a GeoJSON geometry."""
    bbox = geometry_bbox(geometry)
    if bbox is None:
        return None
    min_lng, min_lat, max_lng, max_lat = bbox
    return [round((min_lat + max_lat) / 2, 6), round((min_lng + max_lng) / 2, 6)]


def geometry_bbox(geometry: dict[str, Any] | None) -> list[float] | None:
    """Compute RFC 7946 [min_lng, min_lat, max_lng, max_lat] bbox for a GeoJSON geometry."""
    if not geometry or "coordinates" not in geometry:
        return None
    lons: list[float] = []
    lats: list[float] = []
    for lon, lat in _iter_lon_lat_pairs(geometry["coordinates"]):
        lons.append(lon)
        lats.append(lat)
    if not lons:
        return None
    return [
        round(min(lons), 6),
        round(min(lats), 6),
        round(max(lons), 6),
        round(max(lats), 6),
    ]


def build_cql_filter(ko_code: str, parcel_numbers: list[str]) -> str:
    """Build a safe CQL filter using indexed KO_ID and IN list."""
    if not ko_code.isdigit():
        raise ValueError(f"Invalid KO code: {ko_code!r}")
    quoted: list[str] = []
    for num in parcel_numbers:
        if not _SAFE_PARCEL_RE.match(num):
            continue
        escaped = num.replace("'", "''")
        quoted.append(f"'{escaped}'")
    if not quoted:
        raise ValueError("No valid parcel numbers for CQL query")
    return f"KO_ID = {int(ko_code)} AND ST_PARCELE IN ({', '.join(quoted)})"


def load_geometries_cache(
    path: Path = GEOMETRIES_CACHE_PATH,
) -> dict[str, CachedParcelGeometry]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as f:
        raw = json.load(f)
    cache: dict[str, CachedParcelGeometry] = {}
    for key, payload in raw.items():
        try:
            cache[key] = CachedParcelGeometry.model_validate(payload)
        except Exception:
            logger.warning("Skipping invalid cached geometry %s", key)
    return cache


def save_geometries_cache(
    cache: dict[str, CachedParcelGeometry],
    path: Path = GEOMETRIES_CACHE_PATH,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = {
        key: record.model_dump(mode="json")
        for key, record in sorted(cache.items())
    }
    with path.open("w", encoding="utf-8") as f:
        json.dump(serialized, f, ensure_ascii=False, separators=(",", ":"))


def _needs_fetch(entry: CachedParcelGeometry | None, retry_cutoff: datetime) -> bool:
    if entry is None:
        return True
    if entry.found:
        return False
    try:
        fetched = datetime.fromisoformat(entry.fetched_at)
        if fetched.tzinfo is None:
            fetched = fetched.replace(tzinfo=LJUBLJANA_TZ)
        return fetched < retry_cutoff
    except ValueError:
        return True


def fetch_parcel_batch(
    client,
    ko_code: str,
    parcel_numbers: list[str],
) -> dict[str, CachedParcelGeometry]:
    """Query GURS OGC Features API for a batch of parcels within one KO."""
    now_iso = datetime.now(LJUBLJANA_TZ).isoformat(timespec="seconds")
    valid_nums = [n for n in parcel_numbers if _SAFE_PARCEL_RE.match(n)]
    if not valid_nums or not ko_code.isdigit():
        return {}

    cql = build_cql_filter(ko_code, valid_nums)
    params = {
        "limit": max(100, len(valid_nums) * 2),
        "f": "json",
        "filter": cql,
        "filter-lang": "cql-text",
    }
    resp = get_with_retry(client, GURS_PARCELS_URL, params=params)
    payload = resp.json()

    results: dict[str, CachedParcelGeometry] = {}
    for feature in payload.get("features", []):
        props = feature.get("properties") or {}
        st_parcele = str(props.get("ST_PARCELE") or "").strip()
        if not st_parcele:
            continue
        geom_raw = feature.get("geometry")
        geom = None
        if geom_raw and geom_raw.get("coordinates") is not None:
            geom = {
                "type": geom_raw.get("type"),
                "coordinates": round_coords(geom_raw["coordinates"], 6),
            }
        raw_area = props.get("POVRSINA")
        area_m2 = int(round(float(raw_area))) if raw_area is not None else None
        naziv = str(props.get("NAZIV") or "").strip()
        ko_name = re.sub(r"^\d+\s+", "", naziv) if naziv else None
        eid = str(props.get("EID_PARCELA") or "") or None
        key = parcel_key(ko_code, st_parcele)
        results[key] = CachedParcelGeometry(
            found=True,
            ko_code=ko_code,
            parcel_number=st_parcele,
            ko_name=ko_name,
            area_m2=area_m2,
            eid=eid,
            centroid=geometry_centroid_lat_lon(geom),
            geometry=geom,
            fetched_at=now_iso,
        )

    for num in valid_nums:
        key = parcel_key(ko_code, num)
        if key not in results:
            results[key] = CachedParcelGeometry(
                found=False,
                ko_code=ko_code,
                parcel_number=num,
                fetched_at=now_iso,
            )
    return results


def enrich_geometries(
    offers: dict[str, ScrapedOffer],
    extractions: dict[str, StoredExtraction],
    *,
    batch_size: int = GURS_BATCH_SIZE,
    max_workers: int = 4,
    cache_path: Path = GEOMETRIES_CACHE_PATH,
) -> dict[str, CachedParcelGeometry]:
    """Fetch GURS geometries incrementally for all active extracted parcels."""
    cache = load_geometries_cache(cache_path)
    retry_cutoff = datetime.now(LJUBLJANA_TZ) - timedelta(days=GURS_NOT_FOUND_RETRY_DAYS)

    by_ko: dict[str, set[str]] = defaultdict(set)
    for offer in offers.values():
        if not is_offer_active(offer):
            continue
        ext = extractions.get(offer.id)
        if not ext or not ext.data:
            continue
        for parcel in ext.data.parcels:
            ko_code = normalize_ko_code(parcel.ko_code or offer.html_ko_code)
            if not ko_code or not parcel.parcel_number:
                continue
            key = parcel_key(ko_code, parcel.parcel_number)
            if _needs_fetch(cache.get(key), retry_cutoff):
                by_ko[ko_code].add(parcel.parcel_number)

    batches: list[tuple[str, list[str]]] = []
    for ko_code, nums in sorted(by_ko.items()):
        sorted_nums = sorted(nums)
        for i in range(0, len(sorted_nums), batch_size):
            batches.append((ko_code, sorted_nums[i : i + batch_size]))

    total_parcels = sum(len(nums) for _, nums in batches)
    logger.info(
        "Geometries cache has %d entries; fetching %d parcels in %d batches",
        len(cache),
        total_parcels,
        len(batches),
    )
    if not batches:
        return cache

    found_count = 0
    miss_count = 0
    failed_batches = 0

    with create_http_client(timeout=30.0) as client:
        try:
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                future_map = {
                    pool.submit(fetch_parcel_batch, client, ko_code, nums): (ko_code, nums)
                    for ko_code, nums in batches
                }
                for idx, future in enumerate(as_completed(future_map), 1):
                    ko_code, nums = future_map[future]
                    try:
                        batch_result = future.result()
                        for key, entry in batch_result.items():
                            cache[key] = entry
                            if entry.found:
                                found_count += 1
                            else:
                                miss_count += 1
                    except Exception as exc:
                        failed_batches += 1
                        logger.warning(
                            "GURS batch failed for KO %s (%d parcels): %s",
                            ko_code,
                            len(nums),
                            exc,
                        )
                    if idx % 20 == 0:
                        save_geometries_cache(cache, cache_path)
                        logger.info("GURS progress: %d/%d batches", idx, len(batches))
        finally:
            save_geometries_cache(cache, cache_path)

    logger.info(
        "GURS enrichment complete: %d found, %d not found, %d failed batches (cache total: %d)",
        found_count,
        miss_count,
        failed_batches,
        len(cache),
    )
    return cache
