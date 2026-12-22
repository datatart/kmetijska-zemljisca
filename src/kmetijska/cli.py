"""Command-line interface for kmetijska-zemljisca pipeline."""

from __future__ import annotations

import argparse
import logging

from dotenv import load_dotenv

from kmetijska.config import DEFAULT_GEMINI_MODEL, DEFAULT_GEMINI_RPM
from kmetijska.extractor import extract_new_offers, load_extractions_cache
from kmetijska.gurs import enrich_geometries
from kmetijska.ko import KoRegistry
from kmetijska.publisher import publish_all
from kmetijska.scraper import load_offers_cache, scrape_offers


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def main(argv: list[str] | None = None) -> int:
    load_dotenv()

    parser = argparse.ArgumentParser(
        prog="kmetijska",
        description="e-Uprava agricultural land offers scraper, Gemini extractor, and publisher.",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging")
    sub = parser.add_subparsers(dest="command", required=True)

    p_scrape = sub.add_parser("scrape", help="Fetch RSS feed and incrementally scrape detail pages")
    p_scrape.add_argument("--force", action="store_true", help="Re-scrape all detail pages")

    p_extract = sub.add_parser("extract", help="Extract structured data from new PDFs via Gemini")
    p_extract.add_argument("--max-extract", type=int, default=None, help="Cap PDFs per run")
    p_extract.add_argument("--retry-errors", action="store_true", help="Retry failed extractions")
    p_extract.add_argument("--model", default=DEFAULT_GEMINI_MODEL, help="Gemini model name")
    p_extract.add_argument(
        "--rpm",
        type=float,
        default=DEFAULT_GEMINI_RPM,
        help="Max Gemini requests per minute (free-tier pacing)",
    )
    p_extract.add_argument("--max-workers", type=int, default=2, help="Concurrent worker threads")

    sub.add_parser("geometries", help="Fetch missing parcel geometries from GURS OGC API")
    sub.add_parser("publish", help="Generate data/active_offers.json and prune expired caches")

    p_run = sub.add_parser(
        "run",
        help="Run full pipeline: scrape -> extract -> geometries -> publish",
    )
    p_run.add_argument("--force-scrape", action="store_true", help="Re-scrape all detail pages")
    p_run.add_argument("--max-extract", type=int, default=None, help="Cap PDFs per run")
    p_run.add_argument("--retry-errors", action="store_true", help="Retry failed extractions")
    p_run.add_argument("--model", default=DEFAULT_GEMINI_MODEL, help="Gemini model name")
    p_run.add_argument(
        "--rpm",
        type=float,
        default=DEFAULT_GEMINI_RPM,
        help="Max Gemini requests per minute (free-tier pacing)",
    )
    p_run.add_argument("--max-workers", type=int, default=2, help="Concurrent worker threads")
    p_run.add_argument("--skip-extract", action="store_true", help="Skip Gemini PDF extraction")
    p_run.add_argument("--skip-geometries", action="store_true", help="Skip GURS geometry fetch")

    args = parser.parse_args(argv)
    _setup_logging(args.verbose)
    ko_reg = KoRegistry.from_file()

    if args.command == "scrape":
        scrape_offers(ko_reg, force_refresh=args.force)
    elif args.command == "extract":
        offers = load_offers_cache()
        extract_new_offers(
            offers,
            ko_reg,
            max_extract=args.max_extract,
            retry_errors=args.retry_errors,
            model=args.model,
            rpm=args.rpm,
            max_workers=args.max_workers,
        )
    elif args.command == "geometries":
        offers = load_offers_cache()
        extractions = load_extractions_cache()
        enrich_geometries(offers, extractions)
    elif args.command == "publish":
        publish_all(ko_reg)
    elif args.command == "run":
        offers = scrape_offers(ko_reg, force_refresh=args.force_scrape)
        if not args.skip_extract:
            extractions = extract_new_offers(
                offers,
                ko_reg,
                max_extract=args.max_extract,
                retry_errors=args.retry_errors,
                model=args.model,
                rpm=args.rpm,
                max_workers=args.max_workers,
            )
        else:
            extractions = load_extractions_cache()
        if not args.skip_geometries:
            enrich_geometries(offers, extractions)
        publish_all(ko_reg)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
