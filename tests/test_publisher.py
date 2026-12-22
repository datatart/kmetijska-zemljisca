"""Tests for versioned api/v1 publisher bundle and cache pruning."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from kmetijska.ko import KoRegistry
from kmetijska.models import (
    CachedParcelGeometry,
    ExtractedParcel,
    OfferPdfExtraction,
    OfferType,
    ScrapedOffer,
    StoredExtraction,
)
from kmetijska.publisher import build_api_v1_bundle, prune_caches, publish_all


def test_build_api_v1_bundle_multi_ko_and_geojson() -> None:
    ko_reg = KoRegistry({"2119": "ŠENČUR", "2120": "VOGELJE"})
    offers = {
        "100": ScrapedOffer(
            id="100",
            title="Ponudba 1",
            detail_url="https://e-uprava.gov.si/detail?id=100",
            notice_number="330-1/2026",
            institution="Upravna enota Kranj",
            published_date="2026-12-10",
            valid_until="2026-12-25",
            pdf_url="https://e-uprava.gov.si/.download/oglasna/datoteka?file=1&disposition=attachment",
            html_ko_code="2119",
            html_ko_name="ŠENČUR",
            scraped_at="2026-12-22T12:00:00+01:00",
        ),
        "99": ScrapedOffer(
            id="99",
            title="Expired",
            detail_url="https://e-uprava.gov.si/detail?id=99",
            valid_until="2026-12-01",
            scraped_at="2026-12-01T12:00:00+01:00",
        ),
    }
    extractions = {
        "100": StoredExtraction(
            offer_id="100",
            extracted_at="2026-12-22T12:05:00+01:00",
            model="gemini-3.5-flash-lite",
            data=OfferPdfExtraction(
                offer_type=OfferType.PRODAJA,
                total_price_eur=20000.0,
                buyer_known=False,
                parcels=[
                    ExtractedParcel(ko_code="2119", parcel_number="10/1", area_m2=1000),
                    ExtractedParcel(ko_code="2120", parcel_number="20/2", area_m2=1500),
                ],
            ),
        )
    }
    geometries = {
        "2119/10/1": CachedParcelGeometry(
            found=True,
            ko_code="2119",
            parcel_number="10/1",
            ko_name="ŠENČUR",
            eid="100100000001",
            area_m2=2000,
            centroid=[46.245, 14.425],
            geometry={
                "type": "Polygon",
                "coordinates": [[[14.42, 46.24], [14.43, 46.24], [14.43, 46.25], [14.42, 46.24]]],
            },
            fetched_at="2026-12-22T12:06:00+01:00",
        ),
        "2120/20/2": CachedParcelGeometry(
            found=True,
            ko_code="2120",
            parcel_number="20/2",
            ko_name="VOGELJE",
            eid="100100000002",
            area_m2=2000,
            centroid=[46.265, 14.445],
            geometry={
                "type": "Polygon",
                "coordinates": [[[14.44, 46.26], [14.45, 46.26], [14.45, 46.27], [14.44, 46.26]]],
            },
            fetched_at="2026-12-22T12:06:00+01:00",
        ),
    }

    offers_payload, geojson_payload, meta_payload = build_api_v1_bundle(
        offers, extractions, geometries, ko_reg, today=date(2026, 12, 22)
    )
    assert offers_payload["schema_version"] == 1
    assert meta_payload["data_hash"] == offers_payload["data_hash"]
    assert len(meta_payload["data_hash"]) == 16
    assert offers_payload["stats"]["total_active"] == 1
    assert offers_payload["stats"]["with_price"] == 1
    assert offers_payload["stats"]["with_map"] == 1
    assert offers_payload["stats"]["parcel_features"] == 2

    o = offers_payload["offers"][0]
    assert o["ue"] == "Kranj"
    assert o["days_left"] == 3
    assert "disposition=inline" in o["pdf_url"]
    assert o["total_area_m2"] == 4000
    assert o["area_source"] == "gurs"
    assert o["price_per_m2"] == 5.0
    assert o["lat"] == 46.255
    assert o["lng"] == 14.435
    assert o["bbox"] == [14.42, 46.24, 14.45, 46.27]
    assert [k["code"] for k in o["kos"]] == ["2119", "2120"]

    # Offers JSON omits inline geometry arrays and includes explicit join keys & EIDs.
    assert "geometry" not in o["parcels"][0]
    assert o["parcels"][0]["key"] == "2119/10/1"
    assert o["parcels"][0]["eid"] == "100100000001"
    assert o["parcels"][0]["lat"] == 46.245
    assert o["parcels"][0]["lng"] == 14.425

    # GeoJSON FeatureCollection contains flat properties for vector maps.
    assert geojson_payload["type"] == "FeatureCollection"
    assert len(geojson_payload["features"]) == 2
    feat = geojson_payload["features"][0]
    assert feat["id"] == "100:2119/10/1"
    assert feat["properties"]["parcel_key"] == "2119/10/1"
    assert feat["properties"]["eid"] == "100100000001"
    assert feat["properties"]["total_area_m2"] == 4000
    assert feat["properties"]["price_per_m2"] == 5.0

    # Deterministic data_hash across repeated calls
    _, _, meta_again = build_api_v1_bundle(
        offers, extractions, geometries, ko_reg, today=date(2026, 12, 22)
    )
    assert meta_again["data_hash"] == meta_payload["data_hash"]


def test_publish_all_writes_api_v1_files(tmp_path: Path) -> None:
    offers_cache = tmp_path / "offers_cache.json"
    ext_cache = tmp_path / "extractions_cache.json"
    geo_cache = tmp_path / "geometries_cache.json"
    offers_cache.write_text("{}", encoding="utf-8")
    ext_cache.write_text("{}", encoding="utf-8")
    geo_cache.write_text("{}", encoding="utf-8")

    meta_out = tmp_path / "api" / "v1" / "meta.json"
    offers_out = tmp_path / "api" / "v1" / "offers.json"
    parcels_out = tmp_path / "api" / "v1" / "parcels.geojson"

    publish_all(
        KoRegistry({}),
        offers_path=offers_cache,
        extractions_path=ext_cache,
        geometries_path=geo_cache,
        api_meta_path=meta_out,
        api_offers_path=offers_out,
        api_parcels_path=parcels_out,
    )

    assert meta_out.exists()
    assert offers_out.exists()
    assert parcels_out.exists()
    assert json.loads(parcels_out.read_text(encoding="utf-8"))["type"] == "FeatureCollection"


def test_prune_caches_drops_old_offers_and_orphans() -> None:
    offers = {
        "new": ScrapedOffer(
            id="new",
            title="New",
            detail_url="https://example.com/1",
            valid_until="2026-12-21",
            html_ko_code="2119",
            scraped_at="2026-12-05T12:00:00+01:00",
        ),
        "old": ScrapedOffer(
            id="old",
            title="Old",
            detail_url="https://example.com/2",
            valid_until="2026-12-20",
            html_ko_code="1728",
            scraped_at="2026-12-01T12:00:00+01:00",
        ),
    }
    extractions = {
        "new": StoredExtraction(
            offer_id="new",
            extracted_at="2026-12-05T12:00:00+01:00",
            model="gemini-3.5-flash-lite",
            data=OfferPdfExtraction(
                offer_type=OfferType.PRODAJA,
                parcels=[ExtractedParcel(ko_code="2119", parcel_number="10/1")],
            ),
        ),
        "old": StoredExtraction(
            offer_id="old",
            extracted_at="2026-12-01T12:00:00+01:00",
            model="gemini-3.5-flash-lite",
            data=OfferPdfExtraction(
                offer_type=OfferType.PRODAJA,
                parcels=[ExtractedParcel(ko_code="1728", parcel_number="1")],
            ),
        ),
    }
    geometries = {
        "2119/10/1": CachedParcelGeometry(
            found=True, ko_code="2119", parcel_number="10/1", fetched_at="2026-12-05T12:00:00+01:00"
        ),
        "1728/1": CachedParcelGeometry(
            found=True, ko_code="1728", parcel_number="1", fetched_at="2026-12-01T12:00:00+01:00"
        ),
    }

    ko, ke, kg = prune_caches(offers, extractions, geometries, today=date(2026, 12, 22))
    assert list(ko.keys()) == ["new"]
    assert list(ke.keys()) == ["new"]
    assert list(kg.keys()) == ["2119/10/1"]
