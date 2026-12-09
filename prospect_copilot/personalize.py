"""PERSONALIZE: first line citing one real fact from the site + a 3-sentence email."""
from __future__ import annotations

import json
import re

from rapidfuzz import fuzz

from .config import ICPConfig
from .enrich import Enrichment
from .llm import LLMClient, LLMModel
from .logging_setup import get_logger
from .models import Candidate, ScrapeResult
from .prompts import seller_block

log = get_logger("personalize")

FLATTERY = re.compile(
    r"\b(impressive|impressed|amazing|admire|i love|i loved|great work|kudos|congrat\w*|"
    r"hope this (email )?finds you|incredible|fantastic|stellar)\b",
    re.I,
)


class Draft(LLMModel):
    first_line: str
    email_body: str
    cited_fact: str
    source_url: str


def _norm_url(u: str) -> str:
    return u.strip().lower().rstrip("/").replace("://www.", "://").replace("http://", "https://")


def sentence_count(text: str) -> int:
    return len([s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()])


def check_draft(d: Draft, scraped: ScrapeResult) -> tuple[Draft, list[str]]:
    """Validate a draft against the scraped pages. Returns (fixed_draft, problems)."""
    problems: list[str] = []
    urls = {_norm_url(p.url): p for p in scraped.pages}
    # Find the page that best supports the cited fact
    best_page, best_score = None, 0.0
    for p in scraped.pages:
        s = fuzz.partial_ratio(d.cited_fact.lower(), p.text.lower()) if d.cited_fact else 0
        if s > best_score:
            best_page, best_score = p, s
    if _norm_url(d.source_url) not in urls:
        if best_page and best_score >= 60:
            d = d.model_copy(update={"source_url": best_page.url})
        else:
            problems.append(f"source_url must be one of: {', '.join(p.url for p in scraped.pages)}")
    if best_score < 60:
        problems.append("cited_fact must be a concrete fact stated in the website text (quote or near-quote it)")
    if FLATTERY.search(d.first_line + " " + d.email_body):
        problems.append("remove flattery/generic praise words (impressive, admire, congratulations, ...)")
    n = sentence_count(d.email_body)
    if not 2 <= n <= 4:
        problems.append(f"email_body must be exactly 3 sentences (got {n})")
    if len(d.first_line) > 300:
        problems.append("first_line must be one sentence")
    return d, problems


def build_messages(cfg: ICPConfig, cand: Candidate, scraped: ScrapeResult, enr: Enrichment) -> list[dict]:
    system = (
        "You write concise, specific B2B cold emails. No generic flattery, no hype, no exclamation marks. "
        "Output one JSON object and nothing else."
    )
    user = f"""{seller_block(cfg)}

ACCOUNT: {cand.name} ({cand.domain})
RESEARCH: {json.dumps(enr.model_dump(include={'segment', 'country', 'est_locations', 'multi_site', 'pain_points', 'recent_initiatives', 'tech_maturity_signals'}), ensure_ascii=False)}

WEBSITE TEXT (each page starts with [SOURCE: url]):
\"\"\"
{scraped.combined_text()}
\"\"\"

Write:
- first_line: ONE sentence that cites ONE specific, verifiable fact stated in the website text above
  (a number, a location, a launch, a named program). Neutral tone, no praise words.
- email_body: exactly 3 sentences that follow the first line: (1) a likely challenge that fact implies,
  (2) how {cfg.seller.name} helps, tied to: "{cfg.seller.value_proposition.strip()}", (3) a low-friction ask
  (e.g. a 20-minute call). Do not repeat the first line.
- cited_fact: the fact you used, copied as closely as possible from the website text
- source_url: the [SOURCE: url] of the page that contains that fact

Return JSON: {{"first_line": "...", "email_body": "...", "cited_fact": "...", "source_url": "https://..."}}"""
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def personalize_account(
    llm: LLMClient, cfg: ICPConfig, cand: Candidate, scraped: ScrapeResult, enr: Enrichment
) -> tuple[Draft, list[str]]:
    """Draft, validate against the site, and retry once with feedback if needed.

    Returns (draft, remaining_problems); problems are stored so a human sees them in Review.
    """
    msgs = build_messages(cfg, cand, scraped, enr)
    draft, problems = check_draft(llm.complete_json(msgs, Draft, max_tokens=700), scraped)
    if problems:
        draft, problems = retry_draft(llm, cfg, cand, scraped, enr, draft, problems, msgs)
    return draft, problems


def retry_draft(
    llm: LLMClient,
    cfg: ICPConfig,
    cand: Candidate,
    scraped: ScrapeResult,
    enr: Enrichment,
    draft: Draft,
    problems: list[str],
    msgs: list[dict] | None = None,
) -> tuple[Draft, list[str]]:
    """One request to fix a draft that failed the checks. Keeps whichever version has fewer problems."""
    log.info("Draft for %s needs fixes: %s", cand.domain, "; ".join(problems))
    retry = (msgs or build_messages(cfg, cand, scraped, enr)) + [
        {"role": "assistant", "content": draft.model_dump_json()},
        {"role": "user", "content": "Fix these problems and return the full JSON again:\n- " + "\n- ".join(problems)},
    ]
    draft2, problems2 = check_draft(llm.complete_json(retry, Draft, max_tokens=700), scraped)
    if len(problems2) <= len(problems):
        return draft2, problems2
    return draft, problems
