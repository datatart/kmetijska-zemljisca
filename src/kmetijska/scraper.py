"""Incremental e-Uprava RSS + detail page scraper."""

from __future__ import annotations

import json
import logging
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from pathlib import Path

from bs4 import BeautifulSoup

from kmetijska.config import (
    CACHE_RETENTION_DAYS,
    EUPRAVA_BASE_URL,
    LJUBLJANA_TZ,
    OFFERS_CACHE_PATH,
    RSS_URL,
)
from kmetijska.http import create_http_client, get_with_retry
from kmetijska.ko import KoRegistry
from kmetijska.models import ScrapedOffer

logger = logging.getLogger(__name__)

_ID_RE = re.compile(r"id=(\d+)")
_SL_DATE_RE = re.compile(r"(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})")
_VALID_UNTIL_RE = re.compile(r"objava do\s+(\d{1,2}\.\s*\d{1,2}\.\s*\d{4})", re.IGNORECASE)
_PDF_HREF_RE = re.compile(r"/\.download/oglasna/datoteka")


def parse_slovenian_date_iso(text: str | None) -> str | None:
    """Parse '24. 12. 2026' into ISO '2026-12-24'."""
    if not text:
        return None
    match = _SL_DATE_RE.search(text)
    if not match:
        return None
    day, month, year = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def upgrade_to_https(url: str) -> str:
    """Ensure e-Uprava URLs use HTTPS to avoid extra redirects."""
    url = url.strip()
    if url.startswith("http://e-uprava.gov.si"):
        return "https://" + url[len("http://") :]
    if url.startswith("/"):
        return EUPRAVA_BASE_URL + url
    return url


def fetch_rss_entries(client) -> list[dict[str, str]]:
    """Fetch e-Uprava oglasna deska RSS feed and return agricultural land offers."""
    response = get_with_retry(client, RSS_URL)
    root = ET.fromstring(response.content)

    entries: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for item in root.findall(".//item"):
        title_el = item.find("title")
        link_el = item.find("link")
        if title_el is None or not title_el.text:
            continue
        title = title_el.text.strip()
        if "kmetijsko" not in title.lower():
            continue

        link = upgrade_to_https(link_el.text if link_el is not None and link_el.text else "")
        id_match = _ID_RE.search(link)
        if not id_match:
            continue
        offer_id = id_match.group(1)
        if offer_id in seen_ids:
            continue
        seen_ids.add(offer_id)
        entries.append({"id": offer_id, "title": title, "detail_url": link})

    logger.info("RSS feed returned %d unique agricultural land offers", len(entries))
    return entries


def parse_detail_page(html: str, entry: dict[str, str], ko_reg: KoRegistry) -> ScrapedOffer:
    """Parse an e-Uprava detail page HTML into a ScrapedOffer."""
    soup = BeautifulSoup(html, "lxml")

    institution = ""
    notice_number = ""
    published_date: str | None = None
    valid_until: str | None = None

    all_p = soup.find_all("p")
    for idx, p in enumerate(all_p):
        label = p.get_text(strip=True)
        if label == "Institucija" and not institution:
            parent = p.parent
            link = parent.find("a") if parent else None
            if link:
                institution = link.get_text(strip=True)
        elif label == "Št. dokumenta" and idx + 1 < len(all_p) and not notice_number:
            notice_number = all_p[idx + 1].get_text(strip=True)
        elif label == "Datum in število dni objave" and idx + 1 < len(all_p):
            date_text = all_p[idx + 1].get_text(" ", strip=True)
            published_date = parse_slovenian_date_iso(date_text)
            valid_match = _VALID_UNTIL_RE.search(date_text)
            if valid_match:
                valid_until = parse_slovenian_date_iso(valid_match.group(1))

    pdf_url = ""
    pdf_link = soup.find("a", href=_PDF_HREF_RE)
    if pdf_link and pdf_link.get("href"):
        pdf_url = upgrade_to_https(str(pdf_link["href"]))

    # Restrict KO extraction to main content to avoid header/footer noise.
    ko_code: str | None = None
    ko_name: str | None = None
    main = soup.select_one("#main") or soup
    no_margin_text = " ".join(
        div.get_text(" ", strip=True) for div in main.find_all("div", class_="noMargin")
    )
    if no_margin_text:
        ko_code, ko_name = ko_reg.extract_ko_from_text(no_margin_text)
    if not ko_code:
        ko_code, ko_name = ko_reg.extract_ko_from_text(main.get_text(" ", strip=True))

    return ScrapedOffer(
        id=entry["id"],
        title=entry["title"],
        detail_url=entry["detail_url"],
        notice_number=notice_number,
        institution=institution,
        published_date=published_date,
        valid_until=valid_until,
        pdf_url=pdf_url,
        html_ko_code=ko_code,
        html_ko_name=ko_name,
        scraped_at=datetime.now(LJUBLJANA_TZ).isoformat(timespec="seconds"),
    )


def load_offers_cache(path: Path = OFFERS_CACHE_PATH) -> dict[str, ScrapedOffer]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as f:
        raw = json.load(f)
    offers: dict[str, ScrapedOffer] = {}
    for offer_id, payload in raw.items():
        try:
            offers[str(offer_id)] = ScrapedOffer.model_validate(payload)
        except Exception:
            logger.warning("Skipping invalid cached offer %s", offer_id)
    return offers


def save_offers_cache(offers: dict[str, ScrapedOffer], path: Path = OFFERS_CACHE_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = {
        offer_id: offer.model_dump(mode="json")
        for offer_id, offer in sorted(offers.items())
    }
    with path.open("w", encoding="utf-8") as f:
        json.dump(serialized, f, ensure_ascii=False, separators=(",", ":"))


def is_offer_active(offer: ScrapedOffer, today: date | None = None) -> bool:
    """Return True if offer has not expired as of today (Europe/Ljubljana)."""
    if not offer.valid_until:
        return True
    ref_day = today or datetime.now(LJUBLJANA_TZ).date()
    try:
        return date.fromisoformat(offer.valid_until) >= ref_day
    except ValueError:
        return True


def _is_within_retention(offer: ScrapedOffer, cutoff: date) -> bool:
    if not offer.valid_until:
        return True
    try:
        return date.fromisoformat(offer.valid_until) >= cutoff
    except ValueError:
        return True


def scrape_offers(
    ko_reg: KoRegistry,
    *,
    force_refresh: bool = False,
    max_workers: int = 6,
    cache_path: Path = OFFERS_CACHE_PATH,
) -> dict[str, ScrapedOffer]:
    """Fetch RSS feed and incrementally scrape only new or incomplete detail pages."""
    cache = {} if force_refresh else load_offers_cache(cache_path)

    with create_http_client() as client:
        entries = fetch_rss_entries(client)

        to_fetch: list[dict[str, str]] = []
        for entry in entries:
            existing = cache.get(entry["id"])
            if (
                force_refresh
                or existing is None
                or not existing.pdf_url
                or not existing.institution
            ):
                to_fetch.append(entry)

        logger.info(
            "Offers cache has %d entries; fetching %d new/incomplete detail pages",
            len(cache),
            len(to_fetch),
        )

        failed = 0
        if to_fetch:
            def _fetch_one(entry: dict[str, str]) -> ScrapedOffer:
                resp = get_with_retry(client, entry["detail_url"])
                return parse_detail_page(resp.text, entry, ko_reg)

            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                future_map = {pool.submit(_fetch_one, entry): entry for entry in to_fetch}
                for done_idx, future in enumerate(as_completed(future_map), 1):
                    entry = future_map[future]
                    try:
                        offer = future.result()
                        cache[offer.id] = offer
                    except Exception as exc:
                        failed += 1
                        logger.warning("Failed to scrape offer %s: %s", entry["id"], exc)
                    if done_idx % 50 == 0 or done_idx == len(to_fetch):
                        logger.info("Scraped %d/%d detail pages", done_idx, len(to_fetch))

    today = datetime.now(LJUBLJANA_TZ).date()
    cutoff = today - timedelta(days=CACHE_RETENTION_DAYS)
    pruned = {oid: o for oid, o in cache.items() if _is_within_retention(o, cutoff)}
    save_offers_cache(pruned, cache_path)

    active_count = sum(1 for o in pruned.values() if is_offer_active(o, today))
    logger.info(
        "Scrape complete: %d cached (%d active, %d failed this run)",
        len(pruned),
        active_count,
        failed,
    )
    return pruned
