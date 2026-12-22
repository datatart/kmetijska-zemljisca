"""Structured PDF extraction via Gemini 3.5 Flash-Lite."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any

from google import genai
from google.genai import types

from kmetijska.config import (
    DEFAULT_GEMINI_MODEL,
    DEFAULT_GEMINI_RPM,
    EXTRACTIONS_CACHE_PATH,
    LJUBLJANA_TZ,
    MAX_INLINE_PDF_BYTES,
)
from kmetijska.http import create_http_client, get_with_retry
from kmetijska.ko import KoRegistry
from kmetijska.models import (
    ExtractedParcel,
    OfferPdfExtraction,
    ScrapedOffer,
    StoredExtraction,
)
from kmetijska.scraper import is_offer_active

logger = logging.getLogger(__name__)

_FATAL_ERROR_TOKENS = ("404", "NOT_FOUND", "401", "403", "API_KEY_INVALID", "UNAUTHENTICATED")
_TRANSIENT_ERROR_TOKENS = (
    "429",
    "RESOURCE_EXHAUSTED",
    "503",
    "UNAVAILABLE",
    "500",
    "DEADLINE_EXCEEDED",
    "timed out",
    "Timeout",
)
_DAILY_QUOTA_TOKENS = ("PerDay", "per day", "daily", "GenerateRequestsPerDay")
_RETRY_DELAY_RE = re.compile(
    r"(?:retryDelay['\"]?\s*[:=]\s*['\"]?|retry\s+in\s+)(\d+(?:\.\d+)?)s",
    re.IGNORECASE,
)
_RATE_LIMIT_BACKOFFS = (20.0, 45.0, 65.0)
_TRANSIENT_BACKOFFS = (5.0, 12.0, 25.0)

EXTRACTION_PROMPT = """\
Analyze this Slovenian agricultural land offer document (Ponudba za prodajo / zakup
kmetijskega zemljišča) from e-Uprava and extract structured data matching the schema.

Rules:
1. offer_type: 'prodaja' (sale), 'zakup' (lease), 'menjava' (exchange), or 'unknown'.
2. Numbers use Slovenian formatting: '.' is thousands separator and ',' is decimal
   separator (e.g. '21.000,00 EUR' -> 21000.0, '1.250 m2' -> 1250). Return numbers only.
3. total_price_eur: total asking price in EUR (or total/annual rent for lease if stated).
   Null if missing or <= 0.
4. total_area_m2: total offered area in m² if stated. Null if missing.
5. buyer_known: true if the document states the buyer is known ('kupec je znan' /
   pre-agreed buyer), false if explicitly not known ('kupec ni znan'), null otherwise.
6. parcels: list EVERY distinct offered parcel from tables or text.
   - ko_code: numeric cadastral municipality code (šifra k.o.) without leading zeros
     (e.g. '2119'). If a document covers multiple k.o., assign each parcel its own k.o.
   - ko_name: cadastral municipality name (ime k.o.).
   - parcel_number: official parcel number (parcelna številka), e.g. '1234/5' or '842'.
     CRITICAL: Do NOT confuse ownership shares ('1/1', '1/2', '3/16'), dates
     ('12. 5. 2026'), or document/case numbers ('330-824/2026-6218-5') with parcel numbers!
   - share: ownership/offered share (delež) such as '1/1' or '1/2'.
   - area_m2: area of that individual parcel in m² (if listed).
   - price_eur: price of that individual parcel in EUR (if listed individually).
   - land_use: concise Slovenian land use / culture (e.g. 'njiva', 'travnik', 'pašnik',
     'gozd', 'sadovnjak', 'vinograd').
7. notes: brief Slovenian note only for notable conditions (e.g. building included,
   easement, lease duration, special terms); otherwise null."""


class DailyQuotaExhaustedError(RuntimeError):
    """Raised when Gemini returns a daily free-tier quota exhaustion error."""


class RateLimiter:
    """Thread-safe minimum-interval request pacer for staying under RPM limits."""

    def __init__(self, rpm: float) -> None:
        self.rpm = rpm
        self._min_interval = (60.0 / rpm) if rpm and rpm > 0 else 0.0
        self._lock = threading.Lock()
        self._next_allowed = 0.0

    def wait(self, stop_event: threading.Event | None = None) -> bool:
        """Sleep until the next call slot. Returns False if stopped while waiting."""
        if self._min_interval <= 0:
            return not (stop_event and stop_event.is_set())

        with self._lock:
            now = time.monotonic()
            delay = max(0.0, self._next_allowed - now)
            self._next_allowed = max(now, self._next_allowed) + self._min_interval

        if delay <= 0:
            return not (stop_event and stop_event.is_set())
        if stop_event is not None:
            return not stop_event.wait(delay)
        time.sleep(delay)
        return True


def _is_fatal_api_error(error_msg: str) -> bool:
    return any(token in error_msg for token in _FATAL_ERROR_TOKENS)


def _is_transient_error(error_msg: str) -> bool:
    return any(token in error_msg for token in _TRANSIENT_ERROR_TOKENS)


def _is_rate_limit_error(error_msg: str) -> bool:
    return "429" in error_msg or "RESOURCE_EXHAUSTED" in error_msg


def _is_daily_quota_error(error_msg: str) -> bool:
    return _is_rate_limit_error(error_msg) and any(
        token in error_msg for token in _DAILY_QUOTA_TOKENS
    )


def _parse_retry_delay(error_msg: str) -> float | None:
    match = _RETRY_DELAY_RE.search(error_msg)
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def load_extractions_cache(
    path: Path = EXTRACTIONS_CACHE_PATH,
) -> dict[str, StoredExtraction]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as f:
        raw = json.load(f)
    result: dict[str, StoredExtraction] = {}
    dropped_stale = 0
    for offer_id, payload in raw.items():
        try:
            record = StoredExtraction.model_validate(payload)
        except Exception:
            logger.warning("Skipping invalid cached extraction %s", offer_id)
            continue
        if record.error and (
            _is_transient_error(record.error) or _is_fatal_api_error(record.error)
        ):
            dropped_stale += 1
            continue
        result[str(offer_id)] = record
    if dropped_stale:
        logger.info("Dropped %d stale transient/fatal error entries from cache", dropped_stale)
    return result


def save_extractions_cache(
    cache: dict[str, StoredExtraction],
    path: Path = EXTRACTIONS_CACHE_PATH,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = {
        offer_id: record.model_dump(mode="json")
        for offer_id, record in sorted(cache.items())
    }
    with path.open("w", encoding="utf-8") as f:
        json.dump(serialized, f, ensure_ascii=False, separators=(",", ":"))


def _clean_parcel_number(raw: str, notice_number: str) -> str | None:
    """Normalize a parcel number and discard obvious non-parcel artifacts."""
    cleaned = re.sub(r"\s*/\s*", "/", raw.strip())
    cleaned = re.sub(r"\s+", "", cleaned)
    if not cleaned:
        return None
    if notice_number and cleaned in notice_number.replace(" ", ""):
        return None
    # Reject year-like suffixes such as 18/2025 or 330/2026.
    if re.match(r"^\d+/(?:19|20)\d{2}$", cleaned):
        return None
    # Reject strings containing anything unexpected for Slovenian parcel numbers.
    if not re.match(r"^\*?\d+(?:/\d+)?$", cleaned):
        return None
    return cleaned


def sanitize_extraction(
    extraction: OfferPdfExtraction,
    offer: ScrapedOffer,
    ko_reg: KoRegistry,
) -> OfferPdfExtraction:
    """Normalize codes, numbers, and deduplicate extracted parcels."""
    total_price = (
        round(extraction.total_price_eur, 2)
        if extraction.total_price_eur is not None and extraction.total_price_eur > 0
        else None
    )
    total_area = (
        int(extraction.total_area_m2)
        if extraction.total_area_m2 is not None and extraction.total_area_m2 > 0
        else None
    )

    cleaned_parcels: list[ExtractedParcel] = []
    seen_keys: set[tuple[str | None, str, str | None]] = set()
    for p in extraction.parcels:
        parcel_num = _clean_parcel_number(p.parcel_number, offer.notice_number)
        if not parcel_num:
            continue

        ko_code, ko_name = ko_reg.resolve(p.ko_code, p.ko_name)
        if not ko_code and offer.html_ko_code:
            ko_code, ko_name = ko_reg.resolve(offer.html_ko_code, offer.html_ko_name)

        share = re.sub(r"\s+", "", p.share.strip()) if p.share else None
        key = (ko_code, parcel_num, share)
        if key in seen_keys:
            continue
        seen_keys.add(key)

        area_m2 = int(p.area_m2) if p.area_m2 is not None and p.area_m2 > 0 else None
        price_eur = round(p.price_eur, 2) if p.price_eur is not None and p.price_eur > 0 else None
        land_use = p.land_use.strip() if p.land_use and p.land_use.strip() else None

        cleaned_parcels.append(
            ExtractedParcel(
                ko_code=ko_code,
                ko_name=ko_name,
                parcel_number=parcel_num,
                share=share,
                area_m2=area_m2,
                price_eur=price_eur,
                land_use=land_use,
            )
        )

    # Guard against repeated duplicate '1/1' share mistakenly emitted as parcel number.
    if len(cleaned_parcels) > 1:
        non_ones = [p for p in cleaned_parcels if p.parcel_number != "1/1"]
        if non_ones and len(cleaned_parcels) - len(non_ones) == 1:
            one_parcel = next(p for p in cleaned_parcels if p.parcel_number == "1/1")
            if one_parcel.share in (None, "1/1") and one_parcel.area_m2 is None:
                cleaned_parcels = non_ones

    notes = extraction.notes.strip() if extraction.notes and extraction.notes.strip() else None
    return OfferPdfExtraction(
        offer_type=extraction.offer_type,
        total_price_eur=total_price,
        total_area_m2=total_area,
        buyer_known=extraction.buyer_known,
        parcels=cleaned_parcels,
        notes=notes,
    )


def build_gemini_config() -> types.GenerateContentConfig:
    """Build the strict structured-output Gemini generation config."""
    return types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=OfferPdfExtraction,
        temperature=0.0,
        thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL),
    )


def extract_pdf_bytes_with_gemini(
    client: Any,
    pdf_bytes: bytes,
    *,
    model: str = DEFAULT_GEMINI_MODEL,
    retries: int = 4,
    rate_limiter: RateLimiter | None = None,
    stop_event: threading.Event | None = None,
) -> OfferPdfExtraction:
    """Send raw PDF bytes to Gemini and validate the strict JSON output."""
    if len(pdf_bytes) > MAX_INLINE_PDF_BYTES:
        raise ValueError(f"PDF exceeds inline limit ({len(pdf_bytes) / (1024 * 1024):.1f} MB)")

    config = build_gemini_config()
    contents = [
        types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"),
        EXTRACTION_PROMPT,
    ]

    last_exc: Exception | None = None
    for attempt in range(retries):
        if stop_event is not None and stop_event.is_set():
            raise DailyQuotaExhaustedError("Extraction halted after quota exhaustion")
        if rate_limiter is not None and not rate_limiter.wait(stop_event):
            raise DailyQuotaExhaustedError("Extraction halted after quota exhaustion")

        try:
            response = client.models.generate_content(
                model=model,
                contents=contents,
                config=config,
            )
            if not response.text:
                raise ValueError("Gemini returned empty response text")
            return OfferPdfExtraction.model_validate_json(response.text)
        except Exception as exc:
            last_exc = exc
            msg = str(exc)
            if _is_daily_quota_error(msg):
                logger.warning("Gemini daily quota exhausted: %s", msg[:800])
                raise DailyQuotaExhaustedError(msg[:800]) from exc

            if _is_transient_error(msg) and attempt < retries - 1:
                backoffs = (
                    _RATE_LIMIT_BACKOFFS if _is_rate_limit_error(msg) else _TRANSIENT_BACKOFFS
                )
                base_delay = backoffs[min(attempt, len(backoffs) - 1)]
                parsed_delay = _parse_retry_delay(msg)
                delay = max(parsed_delay + 2.0, base_delay) if parsed_delay else base_delay
                logger.warning(
                    "Gemini transient error (attempt %d/%d): %s; sleeping %.1fs",
                    attempt + 1,
                    retries,
                    msg[:800],
                    delay,
                )
                if stop_event is not None:
                    if stop_event.wait(delay):
                        raise DailyQuotaExhaustedError(
                            "Extraction halted after quota exhaustion"
                        ) from exc
                else:
                    time.sleep(delay)
                continue
            raise

    assert last_exc is not None
    raise last_exc


def extract_new_offers(
    offers: dict[str, ScrapedOffer],
    ko_reg: KoRegistry,
    *,
    max_extract: int | None = None,
    retry_errors: bool = False,
    model: str = DEFAULT_GEMINI_MODEL,
    rpm: float = DEFAULT_GEMINI_RPM,
    max_workers: int = 2,
    cache_path: Path = EXTRACTIONS_CACHE_PATH,
    genai_client: Any | None = None,
) -> dict[str, StoredExtraction]:
    """Incrementally extract PDFs for active offers missing from extractions cache."""
    cache = load_extractions_cache(cache_path)
    active_offers = [o for o in offers.values() if is_offer_active(o)]
    active_offers.sort(key=lambda o: (o.published_date or "", o.id), reverse=True)

    pending: list[ScrapedOffer] = []
    for offer in active_offers:
        if not offer.pdf_url:
            continue
        existing = cache.get(offer.id)
        if existing is None or (retry_errors and existing.error is not None):
            pending.append(offer)

    if max_extract is not None and max_extract >= 0:
        pending = pending[:max_extract]

    logger.info(
        "Extraction cache has %d records; %d active offers queued "
        "(model=%s, rpm=%.1f, workers=%d)",
        len(cache),
        len(pending),
        model,
        rpm,
        max_workers,
    )
    if not pending:
        return cache

    if genai_client is None:
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise RuntimeError(
                "GEMINI_API_KEY environment variable is required for PDF extraction. "
                "Set it in .env / GitHub Actions secrets, or pass --skip-extract."
            )
        genai_client = genai.Client(api_key=api_key)

    succeeded = 0
    failed = 0
    fatal_errors = 0
    since_checkpoint = 0
    quota_halted = False
    stop_event = threading.Event()
    rate_limiter = RateLimiter(rpm)

    with create_http_client(timeout=45.0) as http_client:
        def _process_one(offer: ScrapedOffer) -> StoredExtraction | None:
            if stop_event.is_set():
                return None
            now_iso = datetime.now(LJUBLJANA_TZ).isoformat(timespec="seconds")
            try:
                pdf_resp = get_with_retry(http_client, offer.pdf_url)
                raw_ext = extract_pdf_bytes_with_gemini(
                    genai_client,
                    pdf_resp.content,
                    model=model,
                    rate_limiter=rate_limiter,
                    stop_event=stop_event,
                )
                clean_ext = sanitize_extraction(raw_ext, offer, ko_reg)
                return StoredExtraction(
                    offer_id=offer.id,
                    extracted_at=now_iso,
                    model=model,
                    data=clean_ext,
                )
            except DailyQuotaExhaustedError as exc:
                stop_event.set()
                return StoredExtraction(
                    offer_id=offer.id,
                    extracted_at=now_iso,
                    model=model,
                    error=f"QUOTA_HALT: {str(exc)[:780]}",
                )
            except Exception as exc:
                err_msg = str(exc)[:800]
                if _is_rate_limit_error(err_msg):
                    stop_event.set()
                return StoredExtraction(
                    offer_id=offer.id,
                    extracted_at=now_iso,
                    model=model,
                    error=err_msg,
                )

        try:
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                future_map = {pool.submit(_process_one, o): o for o in pending}
                for done_idx, future in enumerate(as_completed(future_map), 1):
                    record = future.result()
                    if record is None:
                        continue
                    if record.error:
                        if record.error.startswith("QUOTA_HALT:"):
                            quota_halted = True
                            logger.warning(
                                "[%d/%d] Stopping extraction early (quota exhausted on %s): %s",
                                done_idx,
                                len(pending),
                                record.offer_id,
                                record.error[len("QUOTA_HALT: ") :],
                            )
                            continue

                        failed += 1
                        if _is_fatal_api_error(record.error):
                            fatal_errors += 1
                        elif _is_rate_limit_error(record.error):
                            quota_halted = True

                        logger.warning(
                            "[%d/%d] Extraction failed for %s: %s",
                            done_idx,
                            len(pending),
                            record.offer_id,
                            record.error,
                        )
                        if not (
                            _is_fatal_api_error(record.error)
                            or _is_transient_error(record.error)
                        ):
                            cache[record.offer_id] = record
                            since_checkpoint += 1
                    else:
                        cache[record.offer_id] = record
                        since_checkpoint += 1
                        succeeded += 1
                        price = record.data.total_price_eur if record.data else None
                        n_parcels = len(record.data.parcels) if record.data else 0
                        logger.info(
                            "[%d/%d] Extracted %s: %d parcels, price=%s",
                            done_idx,
                            len(pending),
                            record.offer_id,
                            n_parcels,
                            f"€{price:,.2f}" if price else "-",
                        )
                    if since_checkpoint >= 10:
                        save_extractions_cache(cache, cache_path)
                        since_checkpoint = 0
        finally:
            save_extractions_cache(cache, cache_path)

    if quota_halted:
        logger.warning(
            "Extraction stopped early due to Gemini quota/rate limit after %d succeeded, "
            "%d failed; progress saved so remaining offers retry next run.",
            succeeded,
            failed,
        )
    else:
        logger.info(
            "Extraction complete: %d succeeded, %d failed (cache total: %d)",
            succeeded,
            failed,
            len(cache),
        )
    if pending and succeeded == 0 and fatal_errors > 0:
        raise RuntimeError(f"All {failed} PDF extractions failed")
    return cache
