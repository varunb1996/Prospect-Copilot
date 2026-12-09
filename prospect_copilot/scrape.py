"""SCRAPE: homepage + about / locations / services pages, politely.

Respects robots.txt, rate-limits per host, uses timeouts + retries, caches raw HTML,
and cleans pages to plain text (max 6k chars combined).
"""
from __future__ import annotations

import re
import time
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

from .cache import FileCache
from .dedupe import normalize_domain
from .logging_setup import get_logger
from .models import Page, ScrapeResult

log = get_logger("scrape")

BOT_NAME = "ProspectCopilot"
USER_AGENT = f"Mozilla/5.0 (compatible; {BOT_NAME}/0.1; B2B research; respects robots.txt)"
TIMEOUT = (8, 20)  # connect, read
MAX_TEXT_CHARS = 6000

PAGE_KINDS: dict[str, list[str]] = {
    "about": ["about", "who-we-are", "our-story", "company", "overview", "profile", "corporate"],
    "locations": [
        "locations", "location", "our-hospitals", "hospitals", "network", "branches", "facilities",
        "sites", "plants", "offices", "centres", "centers", "find-us", "where-we-are", "presence", "clinics",
    ],
    "services": [
        "services", "solutions", "products", "what-we-do", "specialities", "specialties", "businesses",
        "capabilities", "insurance",
    ],
}
_SKIP_LINK = re.compile(r"(\.pdf|\.jpg|\.png|\.zip|mailto:|tel:|javascript:|#$|/login|/careers|/jobs|/blog/.+)", re.I)


class Scraper:
    def __init__(self, min_interval_s: float = 1.0, cache: FileCache | None = None, max_extra_pages: int = 3):
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml",
                                     "Accept-Language": "en"})
        self.cache = cache or FileCache("html", suffix=".html")
        self.robots_cache = FileCache("robots", suffix=".txt")
        self.meta_cache = FileCache("html_meta")
        self.min_interval_s = min_interval_s
        self.max_extra_pages = max_extra_pages
        self._last_hit: dict[str, float] = {}
        self._robots: dict[str, RobotFileParser] = {}
        self.live_fetches = 0

    # ------------------------------------------------------------ politeness
    def _wait_for_host(self, host: str) -> None:
        wait = self.min_interval_s - (time.time() - self._last_hit.get(host, 0))
        if wait > 0:
            time.sleep(wait)
        self._last_hit[host] = time.time()

    def _robots_for(self, base: str) -> RobotFileParser:
        host = urlsplit(base).netloc
        if host in self._robots:
            return self._robots[host]
        rp = RobotFileParser()
        robots_url = f"{urlsplit(base).scheme}://{host}/robots.txt"
        cached = self.robots_cache.get_text(robots_url)
        if cached is None:
            try:
                self._wait_for_host(host)
                r = self.session.get(robots_url, timeout=TIMEOUT)
                if r.status_code in (401, 403):
                    cached = "User-agent: *\nDisallow: /"
                elif r.status_code >= 400:
                    cached = ""  # no robots.txt: everything allowed
                else:
                    cached = r.text
            except requests.RequestException:
                cached = ""  # unreachable robots.txt: treat as allowed (standard behaviour)
            self.robots_cache.set_text(robots_url, cached)
        rp.parse(cached.splitlines())
        self._robots[host] = rp
        return rp

    def allowed(self, url: str) -> bool:
        return self._robots_for(url).can_fetch(BOT_NAME, url)

    # ------------------------------------------------------------ fetching
    def fetch(self, url: str, retries: int = 2) -> tuple[str, str] | None:
        """Return (final_url, html) or None. Uses the HTML cache first."""
        meta_key = {"meta": url}
        meta = self.meta_cache.get_json(meta_key)
        if meta is not None:
            html = self.cache.get_text(url)
            if html is not None:
                return meta["final_url"], html
            if meta.get("failed"):
                return None
        if not self.allowed(url):
            log.info("robots.txt disallows %s", url)
            return None
        host = urlsplit(url).netloc
        for attempt in range(retries + 1):
            self._wait_for_host(host)
            try:
                self.live_fetches += 1
                r = self.session.get(url, timeout=TIMEOUT, allow_redirects=True)
                ctype = r.headers.get("content-type", "")
                if r.status_code == 200 and "html" in ctype.lower():
                    r.encoding = r.encoding or r.apparent_encoding
                    self.cache.set_text(url, r.text)
                    self.meta_cache.set_json(meta_key, {"final_url": r.url, "ts": time.time()})
                    return r.url, r.text
                if r.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                    time.sleep(2 * 2**attempt)
                    continue
                log.info("Skip %s (HTTP %s, %s)", url, r.status_code, ctype[:30])
                break
            except requests.RequestException as e:
                if attempt < retries:
                    time.sleep(2 * 2**attempt)
                    continue
                log.info("Fetch failed %s: %s", url, type(e).__name__)
        self.meta_cache.set_json(meta_key, {"failed": True, "ts": time.time()})
        return None

    def _homepage(self, domain: str) -> tuple[str, str] | None:
        for base in (f"https://{domain}/", f"https://www.{domain}/", f"http://www.{domain}/"):
            got = self.fetch(base)
            if got:
                return got
        return None

    # ------------------------------------------------------------ main
    def scrape(self, domain: str) -> ScrapeResult:
        try:
            home = self._homepage(domain)
            if not home:
                return ScrapeResult(domain=domain, error="homepage unreachable or disallowed")
            home_url, html = home
            soup = BeautifulSoup(html, "lxml")
            pages = [Page(url=home_url, kind="home", text=clean_text(soup))]
            for kind, url in pick_links(soup, home_url, domain, self.max_extra_pages):
                got = self.fetch(url)
                if not got:
                    continue
                text = clean_text(BeautifulSoup(got[1], "lxml"))
                if len(text) > 200:
                    pages.append(Page(url=got[0], kind=kind, text=text))
            pages = [p for p in pages if p.text]
            if not pages:
                return ScrapeResult(domain=domain, error="no text content (JS-only site?)")
            return ScrapeResult(domain=domain, pages=pages)
        except Exception as e:  # never let one site crash a run
            log.exception("Scrape crashed for %s", domain)
            return ScrapeResult(domain=domain, error=f"{type(e).__name__}: {e}")


def pick_links(soup: BeautifulSoup, base_url: str, domain: str, max_pages: int = 3) -> list[tuple[str, str]]:
    """Find the best same-site link for each page kind (about, locations, services)."""
    best: dict[str, tuple[int, str]] = {}
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if _SKIP_LINK.search(href):
            continue
        url = urljoin(base_url, href).split("#")[0]
        if normalize_domain(url) != domain:
            continue
        path = urlsplit(url).path.lower().rstrip("/")
        if not path or path.count("/") > 3:
            continue
        text = a.get_text(" ", strip=True).lower()[:60]
        for kind, words in PAGE_KINDS.items():
            score = 0
            for w in words:
                if re.search(rf"(^|/|-){re.escape(w)}($|/|-|\.)", path):
                    score += 3
                if w.replace("-", " ") in text:
                    score += 2
            if score:
                score -= path.count("/")  # prefer shallow pages
                if kind not in best or score > best[kind][0]:
                    best[kind] = (score, url)
    chosen, seen = [], set()
    for kind in ("about", "locations", "services"):
        if kind in best and best[kind][1] not in seen:
            chosen.append((kind, best[kind][1]))
            seen.add(best[kind][1])
    return chosen[:max_pages]


def clean_text(soup: BeautifulSoup, max_chars: int = MAX_TEXT_CHARS) -> str:
    title = soup.title.get_text(strip=True) if soup.title else ""
    desc_tag = soup.find("meta", attrs={"name": "description"}) or soup.find("meta", attrs={"property": "og:description"})
    desc = desc_tag.get("content", "").strip() if desc_tag else ""
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "header", "form", "iframe", "button"]):
        tag.decompose()
    raw = soup.get_text("\n", strip=True)
    seen, lines = set(), []
    for line in raw.splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        if len(line) < 3 or line.lower() in seen:
            continue
        seen.add(line.lower())
        lines.append(line)
    head = " | ".join(x for x in (title, desc) if x)
    text = (head + "\n" if head else "") + "\n".join(lines)
    return text[:max_chars]
