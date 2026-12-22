"""Official Slovenian cadastral municipality (KO) registry and lookup."""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

from kmetijska.config import OFFICIAL_KO_PATH


def normalize_ko_code(code: str | int | None) -> str | None:
    """Normalize KO code to digits with no leading zeros."""
    if code is None:
        return None
    cleaned = str(code).strip()
    if not cleaned:
        return None
    match = re.match(r"^0*(\d+)$", cleaned)
    if not match:
        return None
    return match.group(1)


def _fold_text(value: str) -> str:
    """Uppercase, strip diacritics, and collapse whitespace for fuzzy matching."""
    collapsed = re.sub(r"\s+", " ", value.strip()).upper()
    decomposed = unicodedata.normalize("NFKD", collapsed)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


_KO_CODE_NAME_RE = re.compile(
    r"k\.?\s*o\.?\s*(\d{1,4})(?:\s*[-–—]\s*|\s+)([A-ZČŠŽĆĐ][A-ZČŠŽĆĐa-zčšžćđ\s.-]{1,45})",
    re.IGNORECASE,
)
_KO_NAME_ONLY_RE = re.compile(
    r"k\.?\s*o\.?\s+([A-ZČŠŽĆĐ][A-ZČŠŽĆĐ\s-]{2,40}?)"
    r"(?=\s+(?:parc|št\.?|st\.?|štev|v\s+izmeri|povr)|\s*[,\.;:\n\)]|$)",
    re.IGNORECASE,
)


class KoRegistry:
    """Registry backed by data/official_ko_list.json."""

    def __init__(self, code_to_name: dict[str, str]) -> None:
        self.code_to_name: dict[str, str] = {}
        self.name_to_code: dict[str, str] = {}
        self.folded_name_to_code: dict[str, str] = {}

        for raw_code, raw_name in code_to_name.items():
            code = normalize_ko_code(raw_code)
            name = re.sub(r"\s+", " ", str(raw_name).strip())
            if not code or not name:
                continue
            self.code_to_name[code] = name
            upper = name.upper()
            # Keep first canonical code if duplicates exist.
            self.name_to_code.setdefault(upper, code)
            self.folded_name_to_code.setdefault(_fold_text(name), code)

    @classmethod
    def from_file(cls, path: Path = OFFICIAL_KO_PATH) -> KoRegistry:
        if not path.exists():
            return cls({})
        with path.open("r", encoding="utf-8") as f:
            raw = json.load(f)
        return cls(raw)

    def resolve(
        self, ko_code: str | None = None, ko_name: str | None = None
    ) -> tuple[str | None, str | None]:
        """Validate/resolve (ko_code, ko_name) against official registry."""
        norm_code = normalize_ko_code(ko_code)
        if norm_code and norm_code in self.code_to_name:
            return norm_code, self.code_to_name[norm_code]

        if ko_name:
            cleaned = re.sub(r"\s+", " ", ko_name.strip())
            upper = cleaned.upper()
            if upper in self.name_to_code:
                code = self.name_to_code[upper]
                return code, self.code_to_name[code]

            folded = _fold_text(cleaned)
            if folded in self.folded_name_to_code:
                code = self.folded_name_to_code[folded]
                return code, self.code_to_name[code]

            # Cautious prefix fallback only for longer unambiguous names.
            if len(folded) > 5:
                matches = [
                    code
                    for official_folded, code in self.folded_name_to_code.items()
                    if official_folded.startswith(folded)
                ]
                if len(matches) == 1:
                    code = matches[0]
                    return code, self.code_to_name[code]

        return norm_code, ko_name.strip() if ko_name else None

    def extract_ko_from_text(self, text: str) -> tuple[str | None, str | None]:
        """Extract the best matching KO from detail-page text."""
        candidates: list[tuple[float, str, str]] = []

        for raw_code, _raw_name in _KO_CODE_NAME_RE.findall(text):
            code = normalize_ko_code(raw_code)
            if code and code in self.code_to_name:
                candidates.append((0.95, code, self.code_to_name[code]))

        for raw_name in _KO_NAME_ONLY_RE.findall(text):
            cleaned = re.sub(r"\s+", " ", raw_name.strip())
            upper = cleaned.upper()
            if upper in self.name_to_code:
                code = self.name_to_code[upper]
                candidates.append((0.9, code, self.code_to_name[code]))
                continue
            folded = _fold_text(cleaned)
            if folded in self.folded_name_to_code:
                code = self.folded_name_to_code[folded]
                candidates.append((0.85, code, self.code_to_name[code]))
                continue
            if len(folded) > 5:
                matches = [
                    code
                    for official_folded, code in self.folded_name_to_code.items()
                    if official_folded.startswith(folded)
                ]
                if len(matches) == 1:
                    code = matches[0]
                    candidates.append((0.7, code, self.code_to_name[code]))

        if not candidates:
            return None, None
        _, best_code, best_name = max(candidates, key=lambda item: item[0])
        return best_code, best_name
