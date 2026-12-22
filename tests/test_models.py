"""Tests for Pydantic extraction schemas, sanitization, and Gemini config compatibility."""

from __future__ import annotations

import json
from pathlib import Path

from google.genai import types

from kmetijska.extractor import (
    DailyQuotaExhaustedError,
    RateLimiter,
    _is_daily_quota_error,
    _is_fatal_api_error,
    _parse_retry_delay,
    build_gemini_config,
    extract_new_offers,
    extract_pdf_bytes_with_gemini,
    load_extractions_cache,
    sanitize_extraction,
)
from kmetijska.ko import KoRegistry
from kmetijska.models import (
    ExtractedParcel,
    OfferPdfExtraction,
    OfferType,
    ScrapedOffer,
)


def _sample_offer() -> ScrapedOffer:
    return ScrapedOffer(
        id="9725967",
        title="Ponudba za kmetijsko zemljišče št. 330-824/2026-6218-5",
        detail_url="https://e-uprava.gov.si/si/e-uprava/oglasnadeska/podrobnosti-objave.html?id=9725967",
        notice_number="330-824/2026-6218-5",
        institution="Upravna enota Kranj",
        published_date="2026-12-07",
        valid_until="2026-12-22",
        pdf_url="https://e-uprava.gov.si/.download/oglasna/datoteka?file=1&disposition=attachment",
        html_ko_code="2119",
        html_ko_name="ŠENČUR",
        scraped_at="2026-12-22T15:00:00+01:00",
    )


def test_gemini_config_validates_with_schema() -> None:
    cfg = build_gemini_config()
    assert cfg.response_mime_type == "application/json"
    assert cfg.response_schema is OfferPdfExtraction
    assert cfg.temperature == 0.0
    assert cfg.thinking_config is not None
    assert cfg.thinking_config.thinking_level == types.ThinkingLevel.MINIMAL
    schema = OfferPdfExtraction.model_json_schema()
    assert "offer_type" in schema["properties"]
    assert "parcels" in schema["properties"]


def test_sanitize_extraction_cleans_parcels_and_resolves_ko() -> None:
    ko_reg = KoRegistry({"2119": "ŠENČUR", "1728": "LJUBLJANA MESTO"})
    raw = OfferPdfExtraction(
        offer_type=OfferType.PRODAJA,
        total_price_eur=21000.0,
        total_area_m2=5000,
        buyer_known=False,
        parcels=[
            # Inherits html_ko_code when missing in PDF parcel
            ExtractedParcel(
                parcel_number=" 1234 / 5 ",
                share="1 / 2",
                area_m2=5000,
                price_eur=21000.0,
                land_use=" njiva ",
            ),
            # Duplicate should be removed
            ExtractedParcel(
                ko_code="2119",
                parcel_number="1234/5",
                share="1/2",
                area_m2=5000,
            ),
            # Notice-number/year garbage should be dropped
            ExtractedParcel(parcel_number="824/2026", share="1/1"),
            ExtractedParcel(parcel_number="18/2025", share="1/1"),
            # Accent-insensitive KO lookup
            ExtractedParcel(ko_name="Sencur", parcel_number="842", share="1/1", area_m2=-10),
            # Stray 1/1 share with no area alongside real parcels should be dropped
            ExtractedParcel(parcel_number="1/1", share="1/1"),
        ],
        notes=" Brez služnosti ",
    )

    clean = sanitize_extraction(raw, _sample_offer(), ko_reg)
    assert clean.total_price_eur == 21000.0
    assert clean.notes == "Brez služnosti"
    assert [(p.ko_code, p.ko_name, p.parcel_number, p.share, p.area_m2) for p in clean.parcels] == [
        ("2119", "ŠENČUR", "1234/5", "1/2", 5000),
        ("2119", "ŠENČUR", "842", "1/1", None),
    ]


def test_extract_pdf_bytes_with_mock_gemini() -> None:
    class _FakeResponse:
        text = json.dumps(
            {
                "offer_type": "prodaja",
                "total_price_eur": 15500.5,
                "total_area_m2": 3200,
                "buyer_known": True,
                "parcels": [
                    {
                        "ko_code": "2119",
                        "ko_name": "ŠENČUR",
                        "parcel_number": "456/2",
                        "share": "1/1",
                        "area_m2": 3200,
                        "price_eur": 15500.5,
                        "land_use": "travnik",
                    }
                ],
                "notes": None,
            }
        )

    class _FakeModels:
        def generate_content(self, *, model, contents, config):
            assert model == "gemini-3.5-flash-lite"
            assert config.response_schema is OfferPdfExtraction
            assert len(contents) == 2
            return _FakeResponse()

    class _FakeClient:
        models = _FakeModels()

    result = extract_pdf_bytes_with_gemini(_FakeClient(), b"%PDF-1.4 fake")
    assert result.offer_type == OfferType.PRODAJA
    assert result.total_price_eur == 15500.5
    assert result.buyer_known is True
    assert len(result.parcels) == 1
    assert result.parcels[0].parcel_number == "456/2"


def test_is_fatal_api_error() -> None:
    assert _is_fatal_api_error("404 NOT_FOUND: model unavailable") is True
    assert _is_fatal_api_error("403 PERMISSION_DENIED") is True
    assert _is_fatal_api_error("API_KEY_INVALID") is True
    assert _is_fatal_api_error("429 RESOURCE_EXHAUSTED") is False
    assert _is_fatal_api_error("PDF exceeds inline limit") is False


def test_is_daily_quota_error_and_retry_delay() -> None:
    assert _is_daily_quota_error("429 RESOURCE_EXHAUSTED GenerateRequestsPerDay") is True
    assert _is_daily_quota_error("429 RESOURCE_EXHAUSTED requests per day limit") is True
    assert _is_daily_quota_error("429 RESOURCE_EXHAUSTED PerMinute") is False
    assert _parse_retry_delay("Please retry in 34.5s.") == 34.5
    assert _parse_retry_delay("'retryDelay': '18s'") == 18.0
    assert _parse_retry_delay("no delay info") is None


def test_rate_limiter_spaces_requests() -> None:
    import time

    limiter = RateLimiter(rpm=600.0)  # 0.1s interval
    t0 = time.monotonic()
    assert limiter.wait() is True
    assert limiter.wait() is True
    elapsed = time.monotonic() - t0
    assert elapsed >= 0.08


def test_load_extractions_cache_drops_transient_errors(tmp_path: Path) -> None:
    cache_file = tmp_path / "extractions_cache.json"
    cache_file.write_text(
        json.dumps(
            {
                "ok": {
                    "offer_id": "ok",
                    "extracted_at": "2026-12-22T15:00:00+01:00",
                    "model": "gemini-3.5-flash-lite",
                    "data": {"offer_type": "prodaja", "parcels": []},
                },
                "err429": {
                    "offer_id": "err429",
                    "extracted_at": "2026-12-22T15:00:00+01:00",
                    "model": "gemini-3.5-flash-lite",
                    "error": "429 RESOURCE_EXHAUSTED",
                },
                "err404": {
                    "offer_id": "err404",
                    "extracted_at": "2026-12-22T15:00:00+01:00",
                    "model": "gemini-3.5-flash-lite",
                    "error": "404 NOT_FOUND",
                },
            }
        ),
        encoding="utf-8",
    )
    loaded = load_extractions_cache(cache_file)
    assert list(loaded.keys()) == ["ok"]


def test_extract_new_offers_stops_cleanly_on_daily_quota(tmp_path: Path, monkeypatch) -> None:
    class _FakeResp:
        status_code = 200
        headers: dict[str, str] = {}
        content = b"%PDF-1.4 fake"

        def raise_for_status(self) -> None:
            return None

    class _FakeHttpClient:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, params=None):
            return _FakeResp()

    monkeypatch.setattr(
        "kmetijska.extractor.create_http_client", lambda timeout=45.0: _FakeHttpClient()
    )

    calls = 0

    def _fake_extract(client, pdf_bytes, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return OfferPdfExtraction(offer_type=OfferType.PRODAJA, total_price_eur=1000.0)
        raise DailyQuotaExhaustedError("429 RESOURCE_EXHAUSTED GenerateRequestsPerDay")

    monkeypatch.setattr("kmetijska.extractor.extract_pdf_bytes_with_gemini", _fake_extract)

    o1 = _sample_offer().model_copy(
        update={"id": "101", "published_date": "2026-12-22", "valid_until": "2099-01-01"}
    )
    o2 = _sample_offer().model_copy(
        update={"id": "102", "published_date": "2026-12-21", "valid_until": "2099-01-01"}
    )
    o3 = _sample_offer().model_copy(
        update={"id": "103", "published_date": "2026-12-20", "valid_until": "2099-01-01"}
    )
    cache_path = tmp_path / "extractions_cache.json"
    result = extract_new_offers(
        {"101": o1, "102": o2, "103": o3},
        KoRegistry({"2119": "ŠENČUR"}),
        max_workers=1,
        rpm=600.0,
        cache_path=cache_path,
        genai_client=object(),
    )
    # First succeeded and was preserved; quota error was NOT cached; third was never called.
    assert list(result.keys()) == ["101"]
    assert result["101"].data is not None
    assert calls == 2
