"""Country name matching for the strict geography rule ("US" == "United States of America")."""
from __future__ import annotations

import re

_ALIASES = {
    "us": "united states", "usa": "united states", "u s": "united states", "u s a": "united states",
    "united states of america": "united states", "america": "united states",
    "uk": "united kingdom", "u k": "united kingdom", "great britain": "united kingdom",
    "britain": "united kingdom", "england": "united kingdom", "scotland": "united kingdom",
    "wales": "united kingdom", "northern ireland": "united kingdom", "gb": "united kingdom",
    "nz": "new zealand", "aotearoa": "new zealand", "aotearoa new zealand": "new zealand",
    "uae": "united arab emirates", "u a e": "united arab emirates",
    "bharat": "india", "republic of india": "india",
    "aus": "australia", "au": "australia",
    "ksa": "saudi arabia", "south korea": "korea", "republic of korea": "korea",
}


def normalize_country(name: str) -> str:
    s = re.sub(r"[^a-z ]", " ", (name or "").lower())
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"^the ", "", s)
    return _ALIASES.get(s, s)


def in_target_countries(country: str, targets: list[str]) -> bool | None:
    """True/False if `country` is known; None if it is empty or 'unknown' (can't judge)."""
    c = normalize_country(country)
    if not c or c in ("unknown", "n a", "na", "none", "global", "multiple", "various"):
        return None
    wanted = {normalize_country(t) for t in targets}
    if c in wanted:
        return True
    # "Auckland, New Zealand" / "India (Mumbai)": accept if a target country appears as words
    return any(re.search(rf"\b{re.escape(w)}\b", c) for w in wanted if w)
