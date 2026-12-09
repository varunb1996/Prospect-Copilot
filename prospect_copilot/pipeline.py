"""Orchestrates DISCOVER -> DEDUPE -> SCRAPE -> ENRICH/SCORE -> PERSONALIZE -> LEDGER.

One bad account never stops the run: each account is processed in its own try/except
and the error is stored in the ledger.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Callable

from .config import ICPConfig
from .dedupe import dedupe
from .discover import Searcher, discover
from .assess import assess_account, outside_target_area
from .ledger import Ledger
from .llm import LLMClient, LLMQuotaError
from .logging_setup import get_logger
from .models import Candidate
from .scrape import Scraper

log = get_logger("pipeline")

ProgressFn = Callable[[float, str], None]


@dataclass
class RunStats:
    discovered: int = 0
    skipped_duplicates: int = 0
    scraped: int = 0
    scrape_failed: int = 0
    scored: int = 0
    drafted: int = 0
    outside_area: int = 0
    errors: int = 0
    llm_calls: int = 0
    llm_cache_hits: int = 0
    quota_exhausted: bool = False
    search_blocked: bool = False
    search_message: str = ""
    seconds: float = 0.0
    accounts: list[dict] = field(default_factory=list)

    def summary(self) -> str:
        return (
            f"discovered={self.discovered} scraped={self.scraped} scrape_failed={self.scrape_failed} "
            f"scored={self.scored} drafted={self.drafted} outside_countries={self.outside_area} errors={self.errors} "
            f"llm_calls={self.llm_calls} llm_cache_hits={self.llm_cache_hits} in {self.seconds:.0f}s"
        )


class Pipeline:
    def __init__(
        self,
        cfg: ICPConfig,
        ledger: Ledger | None = None,
        llm: LLMClient | None = None,
        scraper: Scraper | None = None,
        searcher: Searcher | None = None,
        progress: ProgressFn | None = None,
    ):
        self.cfg = cfg
        self.ledger = ledger or Ledger()
        self.llm = llm or LLMClient()
        self.scraper = scraper or Scraper()
        self.searcher = searcher or Searcher()
        self._progress = progress
        self.stats = RunStats()
        self.run_countries: list[str] = list(cfg.countries)

    def progress(self, frac: float, msg: str) -> None:
        log.info(msg)
        if self._progress:
            try:
                self._progress(max(0.0, min(1.0, frac)), msg)
            except Exception:
                pass

    # ------------------------------------------------------------ per account
    def process(self, cand: Candidate) -> bool:
        """Scrape, score and (if qualified) draft one account.

        Returns True if the account counts towards the per-segment target (scraped OK and, with
        strict geography, inside the target countries).
        """
        s = self.stats
        acc_id = self.ledger.add_candidate(cand)
        if acc_id is None and self.ledger.get(cand.domain) is None:
            return False
        row = {"name": cand.name, "domain": cand.domain, "segment": cand.segment, "country": cand.country}
        try:
            scraped = self.scraper.scrape(cand.domain)
            if not scraped.ok:
                s.scrape_failed += 1
                self.ledger.update(cand.domain, scrape_error=scraped.error, scraped_at=_now())
                log.info("  x %s: %s", cand.domain, scraped.error)
                row["result"] = f"scrape failed: {scraped.error}"
                s.accounts.append(row)
                return False
            s.scraped += 1
            self.ledger.update(
                cand.domain,
                scraped_at=_now(),
                scrape_error="",
                pages_json=[{"url": p.url, "kind": p.kind, "chars": len(p.text)} for p in scraped.pages],
            )
            if s.quota_exhausted:
                row["result"] = "scraped (LLM quota exhausted, rerun later)"
                s.accounts.append(row)
                return True

            # One request scores the account and, if it qualifies, drafts the email too
            enr, draft, problems = assess_account(self.llm, self.cfg, cand, scraped, self.run_countries)
            s.scored += 1
            out_of_area = outside_target_area(self.cfg, enr.country, self.run_countries)
            reason = enr.score_reason
            if out_of_area:
                reason = f"Outside target countries (headquartered in {enr.country}). {reason}"
            self.ledger.update(
                cand.domain,
                enrichment_json=enr.model_dump(),
                icp_score=enr.icp_score,
                score_reason=reason,
                status="scored",
                error="",
            )
            row.update(score=enr.icp_score)
            log.info("  = %s scored %d%s", cand.domain, enr.icp_score,
                     f" (outside target countries: {enr.country})" if out_of_area else "")

            if out_of_area:
                s.outside_area += 1
                row["result"] = f"skipped: headquartered in {enr.country}"
            elif draft is not None:
                s.drafted += 1
                self.ledger.update(
                    cand.domain,
                    first_line=draft.first_line,
                    email_body=draft.email_body,
                    cited_fact=draft.cited_fact,
                    fact_source_url=draft.source_url,
                    status="drafted",
                    error=("Draft check: " + "; ".join(problems)) if problems else "",
                )
                row["result"] = "drafted" + (" (with warnings)" if problems else "")
            else:
                row["result"] = "below threshold"
            s.accounts.append(row)
            return not out_of_area  # out-of-area accounts don't count towards the per-segment target
        except LLMQuotaError as e:
            s.quota_exhausted = True
            s.errors += 1
            self.ledger.update(cand.domain, error=str(e)[:500])
            log.error("LLM daily quota exhausted; remaining accounts will be scraped only. %s", e)
            row["result"] = "LLM quota exhausted"
            s.accounts.append(row)
            return True
        except Exception as e:
            s.errors += 1
            log.exception("Account %s failed", cand.domain)
            self.ledger.update(cand.domain, error=f"{type(e).__name__}: {str(e)[:400]}")
            row["result"] = f"error: {type(e).__name__}"
            s.accounts.append(row)
            return False

    # ------------------------------------------------------------ full run
    def run(
        self,
        segments: list[str] | None = None,
        countries: list[str] | None = None,
        limit_per_segment: int | None = None,
        csv_candidates: list[Candidate] | None = None,
        skip_discovery: bool = False,
    ) -> RunStats:
        t0 = time.time()
        cfg = self.cfg
        limit = limit_per_segment or cfg.targets_per_segment
        seg_names = [s.name for s in cfg.segments if not segments or s.name in segments]
        countries = countries or cfg.countries
        self.run_countries = list(countries)

        work: list[tuple[str, list[Candidate], int | None]] = []  # (label, candidates, needed)

        if csv_candidates:
            kept, skipped = dedupe(csv_candidates, self.ledger.all_domains(), self.ledger.all_names())
            self.stats.skipped_duplicates += len(skipped)
            log.info("CSV: %d new, %d skipped as duplicates", len(kept), len(skipped))
            work.append(("CSV upload", kept, None))

        if not skip_discovery:
            known_d, known_n = self.ledger.all_domains(), self.ledger.all_names()
            buffer = max(2, limit // 2)  # extra candidates in case some sites block scraping
            for i, seg in enumerate(seg_names):
                self.progress(0.02 + 0.25 * i / max(1, len(seg_names)), f"Discovering: {seg}")
                cands, dstats = discover(
                    cfg, segments=[seg], countries=countries, limit_per_segment=limit + buffer,
                    known_domains=known_d, known_names=known_n, searcher=self.searcher, llm=self.llm,
                )
                known_d += [c.domain for c in cands]
                known_n += [c.name for c in cands]
                self.stats.skipped_duplicates += dstats.get("duplicates", 0)
                work.append((seg, cands, limit))
                if dstats.get("search_blocked"):
                    self.stats.search_blocked = True
                    self.stats.search_message = dstats.get("search_message", "")
                    log.error("Skipping search for the remaining segments; processing what was found so far.")
                    break

        total = sum((n if n is not None else len(c)) for _, c, n in work) or 1
        done = 0
        for label, cands, needed in work:
            ok = 0
            for cand in cands:
                if needed is not None and ok >= needed:
                    break
                self.stats.discovered += 1
                self.progress(0.3 + 0.7 * done / total, f"[{label}] {cand.name} ({cand.domain})")
                if self.process(cand):
                    ok += 1
                    done += 1
            if needed is not None and ok < needed:
                log.warning("%s: only %d/%d accounts could be processed", label, ok, needed)
                done += needed - ok

        self.stats.llm_calls = self.llm.calls
        self.stats.llm_cache_hits = self.llm.cache_hits
        self.stats.seconds = time.time() - t0
        self.progress(1.0, "Done: " + self.stats.summary())
        self.ledger.log_event(None, "run", json.dumps({k: v for k, v in self.stats.__dict__.items() if k != "accounts"}))
        return self.stats

    def resume(self) -> RunStats:
        """Re-process ledger accounts that were scraped but never scored (e.g. after a quota stop)."""
        rows = [r for r in self.ledger.list_accounts(["new"]) if r["icp_score"] is None and not r["scrape_error"]]
        for i, r in enumerate(rows):
            self.progress(i / max(1, len(rows)), f"Resuming {r['name']}")
            self.process(Candidate(name=r["name"], domain=r["domain"], segment=r["segment"] or "", country=r["country"] or ""))
        self.stats.llm_calls = self.llm.calls
        self.stats.llm_cache_hits = self.llm.cache_hits
        return self.stats


def _now() -> str:
    from .ledger import now

    return now()
