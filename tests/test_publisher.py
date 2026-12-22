"""Tests for publisher payload assembly and cache pruning."""

from __future__ import annotations

from datetime import date

from kmetijska.ko import KoRegistry
from kmetijska.models import (
    CachedParcelGeometry,
    ExtractedParcel,
    OfferPdfExtraction,
    OfferType,
    ScrapedOffer,
    StoredExtraction,
)
from kmetijska.publisher import build_active_payload, prune_caches


def test_build_active_payload_multi_ko_and_price_per_m2() -> None:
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
            model="gemini-2.5-flash",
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
            area_m2=2000,
            centroid=[46.24, 14.42],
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
            area_m2=2000,
            centroid=[46.26, 14.44],
            geometry={
                "type": "Polygon",
                "coordinates": [[[14.44, 46.26], [14.45, 46.26], [14.45, 46.27], [14.44, 46.26]]],
            },
            fetched_at="2026-12-22T12:06:00+01:00",
        ),
    }

    payload = build_active_payload(
        offers, extractions, geometries, ko_reg, today=date(2026, 12, 22)
    )
    assert payload["stats"]["total_active"] == 1
    assert payload["stats"]["with_price"] == 1
    assert payload["stats"]["with_map"] == 1

    o = payload["offers"][0]
    assert o["ue"] == "Kranj"
    assert o["days_left"] == 3
    assert "disposition=inline" in o["pdf_url"]
    assert o["total_area_m2"] == 4000
    assert o["area_source"] == "gurs"
    assert o["price_per_m2"] == 5.0
    assert o["centroid"] == [46.25, 14.43]
    assert [k["code"] for k in o["kos"]] == ["2119", "2120"]


def test_prune_caches_drops_old_offers_and_orphans() -> None:
    offers = {
        "new": ScrapedOffer(
            id="new",
            title="New",
            detail_url="https://example.com/1",
            valid_until="2026-12-20",
            html_ko_code="2119",
            scraped_at="2026-12-05T12:00:00+01:00",
        ),
        "old": ScrapedOffer(
            id="old",
            title="Old",
            detail_url="https://example.com/2",
            valid_until="2026-10-01",
            html_ko_code="1728",
            scraped_at="2026-09-15T12:00:00+01:00",
        ),
    }
    extractions = {
        "new": StoredExtraction(
            offer_id="new",
            extracted_at="2026-12-05T12:00:00+01:00",
            model="gemini-2.5-flash",
            data=OfferPdfExtraction(
                offer_type=OfferType.PRODAJA,
                parcels=[ExtractedParcel(ko_code="2119", parcel_number="10/1")],
            ),
        ),
        "old": StoredExtraction(
            offer_id="old",
            extracted_at="2026-09-15T12:00:00+01:00",
            model="gemini-2.5-flash",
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
            found=True, ko_code="1728", parcel_number="1", fetched_at="2026-09-15T12:00:00+01:00"
        ),
    }

    ko, ke, kg = prune_caches(offers, extractions, geometries, today=date(2026, 12, 22))
    assert list(ko.keys()) == ["new"]
    assert list(ke.keys()) == ["new"]
    assert list(kg.keys()) == ["2119/10/1"]
