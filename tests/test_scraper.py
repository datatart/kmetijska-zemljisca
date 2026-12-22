"""Tests for e-Uprava detail page parsing and date normalization."""

from __future__ import annotations

from kmetijska.ko import KoRegistry
from kmetijska.scraper import parse_detail_page, parse_slovenian_date_iso, upgrade_to_https

SAMPLE_DETAIL_HTML = """
<!DOCTYPE html>
<html lang="sl">
<body>
  <div id="main">
    <h1>Ponudba za kmetijsko zemljišče št. 330-824/2026-6218-5</h1>
    <div class="noMargin">
      Javna objava ponudbe za prodajo k.o. 2119 Šenčur, parcelna št. 123/4
    </div>
    <div>
      <p>Institucija</p>
      <p><a href="/si/organi/ue-kranj">Upravna enota Kranj</a></p>
    </div>
    <p>Št. dokumenta</p>
    <p>330-824/2026-6218-5</p>
    <p>Datum in število dni objave</p>
    <p>7. 12. 2026 (objava do 22. 12. 2026)</p>
    <a href="/.download/oglasna/datoteka?file=877962&amp;disposition=attachment">Ponudba</a>
  </div>
</body>
</html>
"""


def test_parse_slovenian_date_iso() -> None:
    assert parse_slovenian_date_iso("7. 12. 2026") == "2026-12-07"
    assert parse_slovenian_date_iso("24.12.2026 (objava do 8. 1. 2027)") == "2026-12-24"
    assert parse_slovenian_date_iso("32. 13. 2026") is None
    assert parse_slovenian_date_iso(None) is None


def test_upgrade_to_https() -> None:
    assert upgrade_to_https("http://e-uprava.gov.si/test") == "https://e-uprava.gov.si/test"
    assert (
        upgrade_to_https("/.download/oglasna/datoteka?file=1")
        == "https://e-uprava.gov.si/.download/oglasna/datoteka?file=1"
    )


def test_parse_detail_page() -> None:
    ko_reg = KoRegistry({"2119": "ŠENČUR"})
    entry = {
        "id": "9725967",
        "title": "Ponudba za kmetijsko zemljišče št. 330-824/2026-6218-5",
        "detail_url": "https://e-uprava.gov.si/si/e-uprava/oglasnadeska/podrobnosti-objave.html?id=9725967",
    }
    offer = parse_detail_page(SAMPLE_DETAIL_HTML, entry, ko_reg)

    assert offer.id == "9725967"
    assert offer.institution == "Upravna enota Kranj"
    assert offer.notice_number == "330-824/2026-6218-5"
    assert offer.published_date == "2026-12-07"
    assert offer.valid_until == "2026-12-22"
    assert (
        offer.pdf_url
        == "https://e-uprava.gov.si/.download/oglasna/datoteka?file=877962&disposition=attachment"
    )
    assert offer.html_ko_code == "2119"
    assert offer.html_ko_name == "ŠENČUR"
