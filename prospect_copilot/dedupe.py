"""Domain normalisation and fuzzy company-name de-duplication."""
from __future__ import annotations

import re
from typing import Iterable
from urllib.parse import urlsplit

import tldextract
from rapidfuzz import fuzz

from .models import Candidate

# Offline extractor: uses the bundled public-suffix snapshot (no network, works on Streamlit Cloud)
_extract = tldextract.TLDExtract(suffix_list_urls=())

NAME_MATCH_THRESHOLD = 92

_LEGAL_SUFFIXES = {
    "ltd", "limited", "inc", "incorporated", "llc", "llp", "lp", "pvt", "private", "plc",
    "corp", "corporation", "co", "company", "group", "holdings", "holding", "the", "pty",
    "gmbh", "sa", "ag", "nz", "india", "usa", "us",
}


def normalize_domain(value: str) -> str:
    """'https://www.shop.Apollo-Hospitals.co.in/about?x=1' -> 'apollo-hospitals.co.in'.

    Strips scheme, credentials, port, path, query, 'www' and any subdomain.
    Returns '' if no registrable domain can be found.
    """
    if not value:
        return ""
    v = value.strip().lower()
    if "://" not in v:
        v = "http://" + v
    host = urlsplit(v).hostname or ""
    host = host.strip(".")
    if not host:
        return ""
    ext = _extract(host)
    if not ext.suffix or not ext.domain:
        return ""
    return f"{ext.domain}.{ext.suffix}"


def normalize_name(name: str) -> str:
    """'Apollo Hospitals Enterprise Ltd.' -> 'apollo hospitals enterprise'."""
    s = name.lower().replace("&", " and ")
    s = re.sub(r"[^\w\s]", " ", s)
    tokens = [t for t in s.split() if t not in _LEGAL_SUFFIXES]
    return " ".join(tokens)


def names_match(a: str, b: str, threshold: int = NAME_MATCH_THRESHOLD) -> bool:
    na, nb = normalize_name(a), normalize_name(b)
    if not na or not nb:
        return False
    return fuzz.token_sort_ratio(na, nb) >= threshold


def dedupe(
    candidates: Iterable[Candidate],
    existing_domains: Iterable[str] = (),
    existing_names: Iterable[str] = (),
) -> tuple[list[Candidate], list[tuple[Candidate, str]]]:
    """Return (kept, skipped_with_reason).

    Skips candidates without a valid domain, whose domain is already seen (ledger or
    earlier in this batch), or whose name fuzzy-matches a known company.
    """
    seen_domains = {normalize_domain(d) for d in existing_domains if d}
    seen_names = [n for n in existing_names if n]
    ledger_domains = set(seen_domains)
    kept: list[Candidate] = []
    skipped: list[tuple[Candidate, str]] = []

    for c in candidates:
        dom = normalize_domain(c.domain)
        if not dom:
            skipped.append((c, "invalid domain"))
            continue
        if dom in seen_domains:
            skipped.append((c, "already in ledger" if dom in ledger_domains else "duplicate domain"))
            continue
        match = next((n for n in seen_names if names_match(c.name, n)), None)
        if match:
            skipped.append((c, f"name matches '{match}'"))
            continue
        c = c.model_copy(update={"domain": dom})
        kept.append(c)
        seen_domains.add(dom)
        seen_names.append(c.name)
    return kept, skipped
