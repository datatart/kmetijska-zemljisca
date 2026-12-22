"""Pydantic v2 models for scraping, Gemini structured extraction, and GURS cache."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class OfferType(StrEnum):
    PRODAJA = "prodaja"
    ZAKUP = "zakup"
    MENJAVA = "menjava"
    UNKNOWN = "unknown"


class ExtractedParcel(BaseModel):
    """Single parcel extracted from an agricultural land offer PDF."""

    ko_code: str | None = Field(
        default=None,
        description="Cadastral municipality numeric code (šifra k.o.) without leading zeros.",
    )
    ko_name: str | None = Field(
        default=None,
        description="Cadastral municipality name (ime k.o.), e.g. 'Šenčur'.",
    )
    parcel_number: str = Field(
        description=(
            "Official parcel number (parcelna številka), e.g. '1234/5' or '842'. "
            "NEVER put ownership share (1/1, 1/2), date, or document number here."
        ),
    )
    share: str | None = Field(
        default=None,
        description="Ownership/offered share (delež) as fraction string, e.g. '1/1', '1/2'.",
    )
    area_m2: int | None = Field(
        default=None,
        description="Parcel area in square meters (m²) if explicitly listed for this parcel.",
    )
    price_eur: float | None = Field(
        default=None,
        description="Price in EUR for this specific parcel if individually listed.",
    )
    land_use: str | None = Field(
        default=None,
        description="Land use / culture (namenska/dejanska raba), e.g. 'njiva', 'travnik', 'gozd'.",
    )


class OfferPdfExtraction(BaseModel):
    """Strict structured output schema passed directly to Gemini."""

    offer_type: OfferType = Field(
        description="Type of offer: prodaja (sale), zakup (lease), menjava (exchange), or unknown.",
    )
    total_price_eur: float | None = Field(
        default=None,
        description=(
            "Total asking price in EUR (skupna cena), converted from Slovenian format "
            "(e.g. '21.000,00 EUR' -> 21000.0). For lease offers, annual/total rent if stated."
        ),
    )
    total_area_m2: int | None = Field(
        default=None,
        description="Total offered area in square meters (m²) if stated in the document.",
    )
    buyer_known: bool | None = Field(
        default=None,
        description=(
            "True if document states buyer is already known ('kupec je znan' / pre-agreed buyer), "
            "False if explicitly not known ('kupec ni znan'), otherwise null."
        ),
    )
    parcels: list[ExtractedParcel] = Field(
        default_factory=list,
        description="All distinct parcels included in the offer.",
    )
    notes: str | None = Field(
        default=None,
        description="Brief Slovenian note on key conditions (buildings, easement, lease term).",
    )


class StoredExtraction(BaseModel):
    """Cached extraction record stored in data/extractions_cache.json."""

    offer_id: str
    extracted_at: str
    model: str
    data: OfferPdfExtraction | None = None
    error: str | None = None


class ScrapedOffer(BaseModel):
    """Cached e-Uprava notice metadata stored in data/offers_cache.json."""

    id: str
    title: str
    detail_url: str
    notice_number: str = ""
    institution: str = ""
    published_date: str | None = None  # ISO YYYY-MM-DD
    valid_until: str | None = None  # ISO YYYY-MM-DD
    pdf_url: str = ""
    html_ko_code: str | None = None
    html_ko_name: str | None = None
    scraped_at: str


class CachedParcelGeometry(BaseModel):
    """Cached GURS parcel lookup result stored in data/geometries_cache.json."""

    found: bool
    ko_code: str
    parcel_number: str
    ko_name: str | None = None
    area_m2: int | None = None
    eid: str | None = None
    centroid: list[float] | None = None  # [lat, lon]
    geometry: dict[str, Any] | None = None
    fetched_at: str
