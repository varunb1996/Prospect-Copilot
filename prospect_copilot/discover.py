"""DISCOVER: segment x country -> search queries -> company names + official domains.

Uses the free `ddgs` metasearch library (no API key). Results are cached, throttled and
filtered to drop directories, news, Wikipedia, social networks, job boards and listicles.
"""
from __future__ import annotations

import csv
import io
import random
import re
import time
from typing import Callable, Iterable, Iterator
from urllib.parse import urlsplit

from rapidfuzz import fuzz

from .cache import FileCache
from .llm import LLMModel
from .config import ICPConfig, Segment
from .dedupe import dedupe, normalize_domain
from .geo import in_target_countries
from .logging_setup import get_logger
from .models import Candidate
from .settings import get_setting

log = get_logger("discover")

REGIONS = {
    "india": "in-en", "new zealand": "nz-en", "nz": "nz-en", "us": "us-en", "usa": "us-en",
    "united states": "us-en", "uk": "uk-en", "united kingdom": "uk-en", "australia": "au-en",
    "canada": "ca-en", "singapore": "sg-en", "ireland": "ie-en", "south africa": "za-en",
    "germany": "de-de", "france": "fr-fr", "uae": "xa-en", "philippines": "ph-en",
}

BLOCKED_DOMAINS = {
    # encyclopaedias, social, Q&A
    "wikipedia.org", "wikimedia.org", "wikidata.org", "linkedin.com", "facebook.com", "instagram.com",
    "twitter.com", "x.com", "youtube.com", "tiktok.com", "pinterest.com", "reddit.com", "quora.com",
    "medium.com", "substack.com", "github.com", "slideshare.net", "scribd.com",
    # job boards
    "indeed.com", "glassdoor.com", "glassdoor.co.in", "naukri.com", "seek.co.nz", "seek.com.au",
    "monster.com", "ziprecruiter.com", "simplyhired.com", "trade-me.co.nz", "trademe.co.nz",
    "ambitionbox.com", "foundit.in", "shine.com", "careerbuilder.com", "jobstreet.com", "wellfound.com",
    # company databases / directories
    "crunchbase.com", "zoominfo.com", "dnb.com", "owler.com", "craft.co", "tracxn.com", "apollo.io",
    "rocketreach.co", "cbinsights.com", "pitchbook.com", "bloomberg.com", "manta.com", "yelp.com",
    "yellowpages.com", "yellow.co.nz", "justdial.com", "indiamart.com", "tradeindia.com",
    "thomasnet.com", "kompass.com", "europages.com", "clutch.co", "g2.com", "capterra.com",
    "practo.com", "healthgrades.com", "zaubacorp.com", "tofler.in", "opencorporates.com",
    "companieshouse.gov.uk", "bbb.org", "trustpilot.com", "mapquest.com", "google.com", "bing.com",
    "yahoo.com", "duckduckgo.com", "amazon.com", "ebay.com", "alibaba.com", "statista.com",
    "ibisworld.com", "mordorintelligence.com", "marketresearch.com", "grandviewresearch.com",
    # news / media
    "reuters.com", "forbes.com", "fortune.com", "cnbc.com", "cnn.com", "bbc.co.uk", "bbc.com",
    "nytimes.com", "wsj.com", "ft.com", "economist.com", "businessinsider.com", "indiatimes.com",
    "livemint.com", "business-standard.com", "thehindu.com", "hindustantimes.com",
    "financialexpress.com", "moneycontrol.com", "ndtv.com", "nzherald.co.nz", "stuff.co.nz",
    "rnz.co.nz", "newsroom.co.nz", "interest.co.nz", "businessdesk.co.nz", "techcrunch.com",
    "prnewswire.com", "businesswire.com", "globenewswire.com", "fiercehealthcare.com",
    "beckershospitalreview.com", "modernhealthcare.com", "insurancejournal.com", "yourstory.com",
    "inc42.com", "entrepreneur.com", "theguardian.com", "washingtonpost.com", "usnews.com",
}

_PUBLISHER_HINT = re.compile(
    r"(news|times|today|magazine|journal|herald|gazette|tribune|post|blog|wiki|directory|"
    r"listing|ranking|review|jobs|careers|insider|daily|weekly|report)", re.I
)
_LISTICLE_TITLE = re.compile(
    r"(\b(top|best|biggest|largest|leading)\s+(\d+\s+)?[\w\s,&-]*?\b(companies|chains|groups|hospitals|"
    r"insurers|manufacturers|firms|brands|businesses|providers|players|agribusinesses|list)\b|"
    r"\blist of\b|\b\d+\s+(best|top|largest|biggest|leading)\b|\branked\b|\branking\b)",
    re.I,
)
_TITLE_SPLIT = re.compile(r"\s+[|\-–—:·•]\s+|\s*\|\s*")
_GENERIC_TITLE_PARTS = re.compile(r"^(home|homepage|welcome|official (web)?site|about us)$", re.I)


def region_for(country: str) -> str:
    return REGIONS.get(country.strip().lower(), "wt-wt")


def build_queries(segment: Segment, country: str, templates: list[str]) -> list[str]:
    """All queries for one segment x country (keyword-major order, de-duplicated)."""
    out: list[str] = []
    for kw in segment.keywords:
        for tpl in templates:
            q = tpl.format(keyword=kw, country=country, segment=segment.name).strip()
            if q not in out:
                out.append(q)
    return out


def is_blocked(domain: str, extra: Iterable[str] = ()) -> bool:
    d = domain.lower()
    if d in BLOCKED_DOMAINS or d in set(extra):
        return True
    suffix = d.split(".", 1)[-1]
    if d.endswith((".gov", ".edu", ".mil", ".int")) or re.search(r"\.(gov|govt|edu|ac|nic|mil)\.[a-z]{2}$", d):
        return True
    label = d.split(".")[0]
    return bool(_PUBLISHER_HINT.search(label)) and suffix != ""


def is_listicle(title: str, url: str) -> bool:
    path = urlsplit(url).path.strip("/")
    return bool(path) and bool(_LISTICLE_TITLE.search(title or ""))


def company_name_from_title(title: str, domain: str) -> str:
    """Pick the title fragment that best matches the domain label; fall back to the label."""
    label = domain.split(".")[0]
    parts = [p.strip() for p in _TITLE_SPLIT.split(title or "") if p.strip()]
    parts = [p for p in parts if not _GENERIC_TITLE_PARTS.match(p) and len(p) <= 60]
    squashed_label = re.sub(r"[^a-z0-9]", "", label.lower())
    best, best_score = "", 0.0
    for p in parts:
        squashed = re.sub(r"[^a-z0-9]", "", p.lower())
        score = fuzz.partial_ratio(squashed_label, squashed) if squashed else 0
        if score > best_score:
            best, best_score = p, score
    if best and best_score >= 70:
        return best
    return " ".join(w.capitalize() for w in re.split(r"[-_]", label) if w)


def result_to_candidate(r: dict, segment: str, country: str, extra_blocked: Iterable[str] = ()) -> tuple[Candidate | None, str]:
    """Convert one search hit to a Candidate, or (None, reason) if filtered out."""
    href = (r.get("href") or r.get("url") or "").strip()
    if not href.lower().startswith(("http://", "https://")):
        return None, "not an absolute URL"
    domain = normalize_domain(href)
    if not domain:
        return None, "no domain"
    if is_blocked(domain, extra_blocked):
        return None, f"blocked domain {domain}"
    title = r.get("title") or ""
    if is_listicle(title, href):
        return None, f"listicle/article: {title[:60]}"
    name = company_name_from_title(title, domain)
    return (
        Candidate(
            name=name, domain=domain, segment=segment, country=country,
            source="search", source_url=href, snippet=(r.get("body") or "")[:300],
        ),
        "",
    )


class SearchBlockedError(RuntimeError):
    """Search can't continue: engines blocking this server, or the Serper key/credits failing."""


class SearchConfigError(RuntimeError):
    """A problem retrying won't fix, such as a rejected API key or no credits left."""


BLOCKED_MESSAGE = (
    "Web search isn't working from this server: most searches failed or came back empty. "
    "Search engines often block requests from cloud hosts such as Render. Add a free Serper key "
    "(SERPER_API_KEY) to search reliably from a server, upload a CSV of companies on the Run tab, "
    "or run the search on your own computer and use this app to review."
)
SERPER_FAILING_MESSAGE = (
    "Searches through Serper keep failing or coming back empty. Check that SERPER_API_KEY is "
    "correct and that your account at serper.dev still has credits."
)

SERPER_URL = "https://google.serper.dev/search"
# ddgs-style region ("in-en") -> Google country code where they differ
_GL_FIX = {"uk": "gb", "xa": "ae"}


def serper_params(query: str, region: str, max_results: int) -> dict:
    params: dict = {"q": query, "num": 10 if max_results <= 10 else 20}
    if region and region != "wt-wt" and "-" in region:
        country, lang = region.split("-", 1)
        params["gl"] = _GL_FIX.get(country, country)
        params["hl"] = lang
    return params


def parse_serper(data: dict) -> list[dict]:
    """Serper's JSON -> the same {href, title, body} shape ddgs returns."""
    return [
        {"href": r.get("link", ""), "title": r.get("title", ""), "body": r.get("snippet", "")}
        for r in data.get("organic", []) or []
        if r.get("link")
    ]


class Searcher:
    """Throttled, cached search that fails fast when searches are being blocked.

    Uses Serper (Google results through an API) when SERPER_API_KEY is set, which works from cloud
    servers. Otherwise it uses the free `ddgs` library, which works well from a home connection.

    A failed query is retried once after a short pause, then skipped. If most live queries fail or
    return nothing (after at least `min_sample` of them), or `max_consecutive` fail in a row,
    it raises SearchBlockedError so the run stops searching instead of grinding on.
    """

    def __init__(
        self,
        backends: str | None = None,
        min_interval_s: float | None = None,
        cache: FileCache | None = None,
        max_consecutive: int = 4,
        min_sample: int = 5,
        max_bad_ratio: float = 0.7,
        retry_wait_s: float = 2.0,
        serper_key: str | None = None,
    ):
        self.serper_key = (serper_key if serper_key is not None else get_setting("SERPER_API_KEY", "")).strip()
        if backends:
            self.backends = backends
        elif self.serper_key:
            self.backends = "serper"
        else:
            self.backends = get_setting("SEARCH_BACKENDS", "bing,yahoo,duckduckgo")
        if min_interval_s is None:  # an API doesn't need the browser-like pacing
            min_interval_s = 0.3 if self.backends == "serper" else 2.5
        self.min_interval_s = min_interval_s
        self.cache = cache or FileCache("search")
        self.max_consecutive = max_consecutive
        self.min_sample = min_sample
        self.max_bad_ratio = max_bad_ratio
        self.retry_wait_s = retry_wait_s
        self._last = 0.0
        self.live_queries = 0
        self.bad_queries = 0
        self.consecutive_bad = 0

    @property
    def provider(self) -> str:
        return "Serper (Google)" if self.backends == "serper" else f"free engines ({self.backends})"

    def _serper_search(self, query: str, region: str, max_results: int) -> list[dict]:
        import requests

        r = requests.post(
            SERPER_URL,
            headers={"X-API-KEY": self.serper_key, "Content-Type": "application/json"},
            json=serper_params(query, region, max_results),
            timeout=20,
        )
        if r.status_code in (401, 403):
            raise SearchConfigError("Serper rejected the API key. Check SERPER_API_KEY (copy it again from serper.dev).")
        if r.status_code in (400, 402) and "credit" in r.text.lower():
            raise SearchConfigError("Your Serper account is out of credits. Top up at serper.dev or remove SERPER_API_KEY to use the free engines.")
        r.raise_for_status()
        return parse_serper(r.json())[:max_results]

    def _raw_search(self, query: str, region: str, max_results: int) -> list[dict]:
        """One call to the search provider. Raises on network errors / blocks."""
        if self.backends == "serper":
            return self._serper_search(query, region, max_results)
        try:
            from ddgs import DDGS
        except ImportError:  # older package name
            from duckduckgo_search import DDGS  # type: ignore
        return DDGS().text(query, region=region, max_results=max_results, backend=self.backends) or []

    def _throttle(self) -> None:
        wait = self.min_interval_s - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait + random.uniform(0, 0.5))
        self._last = time.time()

    def search(self, query: str, region: str, max_results: int) -> list[dict]:
        key = {"q": query, "region": region, "n": max_results, "b": self.backends}
        hit = self.cache.get_json(key)
        if hit:  # only non-empty results are cached, so a blocked run never poisons the cache
            return hit

        results: list[dict] = []
        error = ""
        for attempt in range(2):  # one quick retry, then give up on this query
            self._throttle()
            try:
                results = self._raw_search(query, region, max_results)
                error = ""
                break
            except SearchConfigError as e:  # bad key / no credits: stop right away
                log.error("Search stopped: %s", e)
                raise SearchBlockedError(str(e)) from e
            except Exception as e:  # ddgs raises its own types for rate limits / no results / timeouts
                error = str(e)
                if "no results" in error.lower():
                    break
                if attempt == 0:
                    time.sleep(self.retry_wait_s)

        self.live_queries += 1
        if results:
            self.consecutive_bad = 0
            self.cache.set_json(key, results)
        else:
            self.bad_queries += 1
            self.consecutive_bad += 1
            log.warning("Search failed for %r: %s", query, (error or "no results")[:100])
            self._check_blocked()
        return results

    def _check_blocked(self) -> None:
        if self.consecutive_bad >= self.max_consecutive or (
            self.live_queries >= self.min_sample and self.bad_queries / self.live_queries >= self.max_bad_ratio
        ):
            message = SERPER_FAILING_MESSAGE if self.backends == "serper" else BLOCKED_MESSAGE
            log.error(
                "Stopping search: %d of %d searches failed (%d in a row). %s",
                self.bad_queries, self.live_queries, self.consecutive_bad, message,
            )
            raise SearchBlockedError(message)


def _query_stream(
    searcher: Searcher, cfg: ICPConfig, segment: Segment, country: str, stats: dict
) -> Iterator[list[Candidate]]:
    """Yields the filtered candidates of one query at a time."""
    for q in build_queries(segment, country, cfg.discovery.query_templates):
        log.info("Search [%s / %s]: %s", segment.name, country, q)
        batch = []
        for r in searcher.search(q, region_for(country), cfg.discovery.results_per_query):
            cand, reason = result_to_candidate(r, segment.name, country, cfg.discovery.extra_blocked_domains)
            if cand is None:
                stats["filtered"] = stats.get("filtered", 0) + 1
                log.debug("Filtered: %s (%s)", r.get("href"), reason)
                continue
            batch.append(cand)
        yield batch


# ---------------------------------------------------------------- LLM triage
class TriageItem(LLMModel):
    index: int
    is_target_company: bool
    company_name: str = ""
    country: str = ""
    reason: str = ""


class Triage(LLMModel):
    results: list[TriageItem]


def llm_triage(
    llm, cfg: ICPConfig, segment: Segment, pool: list[Candidate], countries: list[str] | None = None
) -> list[Candidate]:
    """One LLM call: keep only official websites of operating companies in the segment.

    With `strict_geography`, companies the model places outside the target countries are dropped
    here, before any website is read or any scoring request is spent on them.
    """
    lines = [
        f"{i}. domain={c.domain} | title={c.name} | searched_country={c.country} | snippet={c.snippet[:160]}"
        for i, c in enumerate(pool)
    ]
    prompt = (
        f"Target segment: {segment.name} (keywords: {', '.join(segment.keywords)}).\n"
        f"Target countries: {', '.join(cfg.countries)}.\n\n"
        "Below are web search results. For EACH result decide whether the domain is the official website "
        "of a single operating organisation that itself belongs to the target segment. Reject news sites, "
        "magazines, directories, rankings/list articles, marketplaces, associations, government bodies, "
        "job boards, consultancies or software vendors that merely sell TO the segment, and personal blogs.\n"
        "For accepted results give the clean official company name (e.g. 'Apollo Hospitals', not "
        "'Apollohospitals' or a page title) and the country where it is headquartered.\n\n"
        + "\n".join(lines)
        + '\n\nReturn JSON only: {"results": [{"index": 0, "is_target_company": true, '
        '"company_name": "...", "country": "...", "reason": "short"}, ...]} with one entry per result.'
    )
    triage = llm.complete_json(
        [
            {"role": "system", "content": "You are a precise B2B research assistant. Output strict JSON only."},
            {"role": "user", "content": prompt},
        ],
        Triage,
        max_tokens=3000,
    )
    by_idx = {t.index: t for t in triage.results}
    targets = countries or cfg.countries
    kept = []
    for i, c in enumerate(pool):
        t = by_idx.get(i)
        if t and t.is_target_company:
            if cfg.strict_geography and in_target_countries(t.country, targets) is False:
                log.info("  - %s (%s): headquartered in %s, outside %s", t.company_name or c.name,
                         c.domain, t.country, ", ".join(targets))
                continue
            kept.append(c.model_copy(update={
                "name": (t.company_name or c.name).strip()[:120],
                "country": t.country or c.country,
            }))
        elif t:
            log.debug("Triage rejected %s: %s", c.domain, t.reason)
    return kept


def discover_segment(
    cfg: ICPConfig,
    segment: Segment,
    countries: list[str],
    limit: int,
    known_domains: list[str],
    known_names: list[str],
    searcher: Searcher | None = None,
    stats: dict | None = None,
    llm=None,
) -> list[Candidate]:
    """Collect up to `limit` new, de-duplicated candidates, balanced across countries.

    Runs one query per country per round, pools the results, and (if an LLM is given)
    triages the pool in one call. Repeats with more queries until enough are found.
    """
    searcher = searcher or Searcher()
    stats = stats if stats is not None else {}
    streams = {c: _query_stream(searcher, cfg, segment, c, stats) for c in countries}
    found: list[Candidate] = []
    pool: list[Candidate] = []
    pool_domains: set[str] = set()
    use_llm = llm is not None and cfg.discovery.llm_triage
    target_pool = max(limit * 3, 12) if use_llm else limit

    def accept(cands: list[Candidate]) -> None:
        # balance countries: round-robin over accepted candidates grouped by searched country
        by_country: dict[str, list[Candidate]] = {}
        for c in cands:
            by_country.setdefault(c.country, []).append(c)
        while len(found) < limit and any(by_country.values()):
            for k in list(by_country):
                if not by_country[k] or len(found) >= limit:
                    continue
                c = by_country[k].pop(0)
                kept, _ = dedupe([c], known_domains, known_names)
                if not kept:
                    stats["duplicates"] = stats.get("duplicates", 0) + 1
                    continue
                found.append(kept[0])
                known_domains.append(kept[0].domain)
                known_names.append(kept[0].name)
                log.info("  + %s (%s) [%s]", kept[0].name, kept[0].domain, kept[0].country)

    while len(found) < limit and streams:
        # one more query per country
        for country in list(streams):
            try:
                batch = next(streams[country], None)
            except SearchBlockedError as e:
                # keep what's already in the pool, stop searching
                stats["search_blocked"] = True
                stats["search_message"] = str(e)
                streams.clear()
                break
            if batch is None:
                del streams[country]
                continue
            for c in batch:
                kept, _ = dedupe([c], known_domains, known_names)
                if kept and kept[0].domain not in pool_domains:
                    pool.append(kept[0])
                    pool_domains.add(kept[0].domain)
        if len(pool) < target_pool and streams:
            continue
        if not pool:
            continue
        if use_llm:
            try:
                accepted = llm_triage(llm, cfg, segment, pool, countries)
                stats["triage_rejected"] = stats.get("triage_rejected", 0) + len(pool) - len(accepted)
            except Exception as e:  # LLM down / quota: fall back to heuristics
                log.warning("LLM triage failed (%s); using heuristic results", e)
                accepted = pool
        else:
            accepted = pool
        accept(accepted)
        pool = []
        target_pool = max((limit - len(found)) * 3, 8)
    if len(found) < limit:
        log.warning("Only found %d/%d accounts for %s", len(found), limit, segment.name)
    return found


def discover(
    cfg: ICPConfig,
    segments: list[str] | None = None,
    countries: list[str] | None = None,
    limit_per_segment: int | None = None,
    known_domains: list[str] | None = None,
    known_names: list[str] | None = None,
    searcher: Searcher | None = None,
    on_progress: Callable[[str], None] | None = None,
    llm=None,
) -> tuple[list[Candidate], dict]:
    searcher = searcher or Searcher()
    limit = limit_per_segment or cfg.targets_per_segment
    countries = countries or cfg.countries
    segs = [s for s in cfg.segments if not segments or s.name in segments]
    known_domains = list(known_domains or [])
    known_names = list(known_names or [])
    stats: dict = {}
    out: list[Candidate] = []
    log.info("Searching with %s", searcher.provider)
    for seg in segs:
        if on_progress:
            on_progress(f"Discovering {seg.name}")
        out += discover_segment(cfg, seg, countries, limit, known_domains, known_names, searcher, stats, llm=llm)
        if stats.get("search_blocked"):
            break
    stats["found"] = len(out)
    stats["live_queries"] = searcher.live_queries
    return out, stats


# ---------------------------------------------------------------- CSV import
_NAME_COLS = ("company", "company name", "account name", "organization name", "organisation name", "name")
_SITE_COLS = ("website", "company website", "website url", "domain", "company domain", "url")
_IND_COLS = ("segment", "industry", "company industry")
_COUNTRY_COLS = ("country", "company country", "hq country", "billing country")


def _pick(row: dict, cols: tuple[str, ...]) -> str:
    lower = {k.strip().lower(): v for k, v in row.items() if k}
    for c in cols:
        if lower.get(c):
            return str(lower[c]).strip()
    return ""


def candidates_from_csv(data: str | bytes, default_segment: str = "", default_country: str = "") -> list[Candidate]:
    """Parse an Apollo-style (or any) CSV export with company + website columns."""
    if isinstance(data, bytes):
        data = data.decode("utf-8-sig", errors="replace")
    out: list[Candidate] = []
    for row in csv.DictReader(io.StringIO(data)):
        site = _pick(row, _SITE_COLS)
        domain = normalize_domain(site)
        if not domain:
            continue
        name = _pick(row, _NAME_COLS) or domain.split(".")[0].capitalize()
        out.append(
            Candidate(
                name=name, domain=domain, segment=_pick(row, _IND_COLS) or default_segment,
                country=_pick(row, _COUNTRY_COLS) or default_country, source="csv", source_url=site,
            )
        )
    return out
