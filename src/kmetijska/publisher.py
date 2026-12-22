"""Build compact data/active_offers.json and prune expired caches."""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from kmetijska.config import (
    ACTIVE_OFFERS_PATH,
    CACHE_RETENTION_DAYS,
    EXTRACTIONS_CACHE_PATH,
    GEOMETRIES_CACHE_PATH,
    LJUBLJANA_TZ,
    OFFERS_CACHE_PATH,
)
from kmetijska.gurs import load_geometries_cache, parcel_key, save_geometries_cache
from kmetijska.ko import KoRegistry, normalize_ko_code
from kmetijska.models import (
    CachedParcelGeometry,
    OfferType,
    ScrapedOffer,
    StoredExtraction,
)
from kmetijska.scraper import is_offer_active, load_offers_cache, save_offers_cache

logger = logging.getLogger(__name__)


def _inline_pdf_url(url: str) -> str:
    if url and "disposition=attachment" in url:
        return url.replace("disposition=attachment", "disposition=inline")
    return url


def _short_ue(institution: str) -> str:
    return institution.removeprefix("Upravna enota ").strip() if institution else ""


def _compute_days_left(valid_until: str | None, today: date) -> int | None:
    if not valid_until:
        return None
    try:
        return (date.fromisoformat(valid_until) - today).days
    except ValueError:
        return None


def build_active_payload(
    offers: dict[str, ScrapedOffer],
    extractions: dict[str, StoredExtraction],
    geometries: dict[str, CachedParcelGeometry],
    ko_reg: KoRegistry,
    *,
    today: date | None = None,
) -> dict[str, Any]:
    """Combine active offers with extractions and GURS geometries into published JSON."""
    ref_today = today or datetime.now(LJUBLJANA_TZ).date()
    published_offers: list[dict[str, Any]] = []

    for offer in offers.values():
        if not is_offer_active(offer, ref_today):
            continue
        if not offer.detail_url:
            continue

        ext_record = extractions.get(offer.id)
        ext = ext_record.data if ext_record and ext_record.data else None

        ko_map: dict[str, str] = {}
        if offer.html_ko_code:
            code, name = ko_reg.resolve(offer.html_ko_code, offer.html_ko_name)
            if code:
                ko_map[code] = name or ""

        parcels_out: list[dict[str, Any]] = []
        centroids: list[list[float]] = []
        gurs_area_sum = 0
        gurs_area_count = 0
        pdf_area_sum = 0
        has_map = False

        if ext:
            for p in ext.parcels:
                ko_code = normalize_ko_code(p.ko_code or offer.html_ko_code)
                ko_code_res, ko_name_res = ko_reg.resolve(ko_code, p.ko_name or offer.html_ko_name)
                if ko_code_res:
                    ko_map.setdefault(ko_code_res, ko_name_res or "")

                geom_entry = (
                    geometries.get(parcel_key(ko_code_res, p.parcel_number))
                    if ko_code_res
                    else None
                )
                gurs_verified = bool(geom_entry and geom_entry.found)
                gurs_area = geom_entry.area_m2 if geom_entry and geom_entry.found else None
                geometry = geom_entry.geometry if geom_entry and geom_entry.found else None

                if gurs_verified and geom_entry:
                    if geom_entry.ko_name and ko_code_res and not ko_map.get(ko_code_res):
                        ko_map[ko_code_res] = geom_entry.ko_name
                    if geom_entry.centroid:
                        centroids.append(geom_entry.centroid)
                    if geometry:
                        has_map = True
                    if gurs_area:
                        gurs_area_sum += gurs_area
                        gurs_area_count += 1
                if p.area_m2:
                    pdf_area_sum += p.area_m2

                parcels_out.append(
                    {
                        "ko_code": ko_code_res,
                        "ko_name": ko_name_res,
                        "parcel_number": p.parcel_number,
                        "share": p.share,
                        "area_m2": p.area_m2,
                        "gurs_area_m2": gurs_area,
                        "price_eur": p.price_eur,
                        "land_use": p.land_use,
                        "gurs_verified": gurs_verified,
                        "geometry": geometry,
                    }
                )

        # Area preference: GURS sum when verified parcels cover all parcels (or pdf missing),
        # otherwise PDF total_area_m2, else PDF parcel sum.
        total_area_m2: int | None = None
        area_source: str | None = None
        if gurs_area_count > 0 and gurs_area_count == len(parcels_out):
            total_area_m2 = gurs_area_sum
            area_source = "gurs"
        elif ext and ext.total_area_m2:
            total_area_m2 = ext.total_area_m2
            area_source = "pdf"
        elif gurs_area_count > 0:
            total_area_m2 = gurs_area_sum
            area_source = "gurs"
        elif pdf_area_sum > 0:
            total_area_m2 = pdf_area_sum
            area_source = "pdf"

        offer_type = ext.offer_type.value if ext else OfferType.UNKNOWN.value
        total_price_eur = ext.total_price_eur if ext else None
        price_per_m2: float | None = None
        if (
            offer_type == OfferType.PRODAJA.value
            and total_price_eur
            and total_area_m2
            and total_area_m2 > 0
        ):
            price_per_m2 = round(total_price_eur / total_area_m2, 2)

        offer_centroid: list[float] | None = None
        if centroids:
            avg_lat = sum(c[0] for c in centroids) / len(centroids)
            avg_lon = sum(c[1] for c in centroids) / len(centroids)
            offer_centroid = [round(avg_lat, 6), round(avg_lon, 6)]

        kos_list = [
            {"code": code, "name": name}
            for code, name in sorted(ko_map.items(), key=lambda item: int(item[0]))
        ]

        published_offers.append(
            {
                "id": offer.id,
                "notice_number": offer.notice_number or offer.title,
                "ue": _short_ue(offer.institution),
                "institution": offer.institution,
                "published_date": offer.published_date,
                "valid_until": offer.valid_until,
                "days_left": _compute_days_left(offer.valid_until, ref_today),
                "detail_url": offer.detail_url,
                "pdf_url": _inline_pdf_url(offer.pdf_url),
                "offer_type": offer_type,
                "total_price_eur": total_price_eur,
                "total_area_m2": total_area_m2,
                "area_source": area_source,
                "price_per_m2": price_per_m2,
                "buyer_known": ext.buyer_known if ext else None,
                "notes": ext.notes if ext else None,
                "kos": kos_list,
                "parcel_count": len(parcels_out),
                "parcels": parcels_out,
                "centroid": offer_centroid,
                "has_map": has_map,
                "has_extraction": ext is not None,
            }
        )

    published_offers.sort(
        key=lambda item: (
            item["published_date"] or "",
            int(item["id"]) if item["id"].isdigit() else 0,
        ),
        reverse=True,
    )

    stats = {
        "total_active": len(published_offers),
        "with_extraction": sum(1 for o in published_offers if o["has_extraction"]),
        "with_price": sum(1 for o in published_offers if o["total_price_eur"] is not None),
        "with_map": sum(1 for o in published_offers if o["has_map"]),
        "with_ko": sum(1 for o in published_offers if o["kos"]),
    }

    return {
        "generated_at": datetime.now(LJUBLJANA_TZ).isoformat(timespec="seconds"),
        "stats": stats,
        "offers": published_offers,
    }


def prune_caches(
    offers: dict[str, ScrapedOffer],
    extractions: dict[str, StoredExtraction],
    geometries: dict[str, CachedParcelGeometry],
    *,
    today: date | None = None,
    retention_days: int = CACHE_RETENTION_DAYS,
) -> tuple[
    dict[str, ScrapedOffer],
    dict[str, StoredExtraction],
    dict[str, CachedParcelGeometry],
]:
    """Prune expired offers (> retention_days) and unreferenced extraction/geometry entries."""
    ref_today = today or datetime.now(LJUBLJANA_TZ).date()
    cutoff = ref_today - timedelta(days=retention_days)

    kept_offers: dict[str, ScrapedOffer] = {}
    for oid, offer in offers.items():
        if not offer.valid_until:
            kept_offers[oid] = offer
            continue
        try:
            if date.fromisoformat(offer.valid_until) >= cutoff:
                kept_offers[oid] = offer
        except ValueError:
            kept_offers[oid] = offer

    kept_extractions = {oid: ext for oid, ext in extractions.items() if oid in kept_offers}

    referenced_keys: set[str] = set()
    for oid, offer in kept_offers.items():
        ext = kept_extractions.get(oid)
        if not ext or not ext.data:
            continue
        for p in ext.data.parcels:
            ko_code = normalize_ko_code(p.ko_code or offer.html_ko_code)
            if ko_code and p.parcel_number:
                referenced_keys.add(parcel_key(ko_code, p.parcel_number))

    kept_geometries = {key: geom for key, geom in geometries.items() if key in referenced_keys}
    return kept_offers, kept_extractions, kept_geometries


def publish_all(
    ko_reg: KoRegistry,
    *,
    offers_path: Path = OFFERS_CACHE_PATH,
    extractions_path: Path = EXTRACTIONS_CACHE_PATH,
    geometries_path: Path = GEOMETRIES_CACHE_PATH,
    output_path: Path = ACTIVE_OFFERS_PATH,
) -> dict[str, Any]:
    """Prune caches, persist compact files, and write data/active_offers.json."""
    from kmetijska.extractor import load_extractions_cache, save_extractions_cache

    offers = load_offers_cache(offers_path)
    extractions = load_extractions_cache(extractions_path)
    geometries = load_geometries_cache(geometries_path)

    offers, extractions, geometries = prune_caches(offers, extractions, geometries)
    save_offers_cache(offers, offers_path)
    save_extractions_cache(extractions, extractions_path)
    save_geometries_cache(geometries, geometries_path)

    payload = build_active_payload(offers, extractions, geometries, ko_reg)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))

    size_kb = output_path.stat().st_size / 1024
    logger.info(
        "Published %d active offers to %s (%.1f KB) — stats: %s",
        payload["stats"]["total_active"],
        output_path,
        size_kb,
        payload["stats"],
    )
    return payload
