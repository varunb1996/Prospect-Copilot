"""Score and draft in ONE model request (saves a request per qualified account).

The model researches and scores the account; if the score reaches the outreach threshold it also
writes the first line and email in the same reply. The draft still goes through the same checks as
before (fact on the page, real source URL, no flattery, 3 sentences); only if it fails them, or is
missing, is a second request made to fix or write it.
"""
from __future__ import annotations

from .config import ICPConfig
from .enrich import EXAMPLE, Enrichment, build_messages
from .geo import in_target_countries
from .llm import LLMClient
from .logging_setup import get_logger
from .models import Candidate, ScrapeResult
from .personalize import Draft, check_draft, personalize_account, retry_draft

log = get_logger("assess")


class Assessment(Enrichment):
    first_line: str = ""
    email_body: str = ""
    cited_fact: str = ""
    source_url: str = ""

    def enrichment(self) -> Enrichment:
        return Enrichment.model_validate(self.model_dump(include=set(Enrichment.model_fields)))

    def draft(self) -> Draft | None:
        if not (self.first_line.strip() and self.email_body.strip()):
            return None
        return Draft(first_line=self.first_line, email_body=self.email_body,
                     cited_fact=self.cited_fact, source_url=self.source_url)


COMBINED_EXAMPLE = EXAMPLE[:-1] + (
    ', "first_line": "", "email_body": "", "cited_fact": "", "source_url": ""}'
)


def draft_task(cfg: ICPConfig) -> str:
    return f"""
Then, ONLY IF icp_score >= {cfg.min_score_for_outreach}, also write a cold email for {cfg.seller.name}
(otherwise leave these four fields as empty strings):
- first_line: ONE sentence citing ONE specific, verifiable fact stated in the website text (a number, a
  location, a launch, a named program). Neutral tone: no praise words such as impressive, admire,
  congratulations.
- email_body: exactly 3 sentences after the first line: (1) a likely challenge that fact implies,
  (2) how {cfg.seller.name} helps, tied to: "{cfg.seller.value_proposition.strip()}", (3) a low-friction
  ask such as a 20-minute call. Do not repeat the first line.
- cited_fact: the fact you used, copied as closely as possible from the website text
- source_url: the [SOURCE: url] of the page containing that fact
"""


def outside_target_area(cfg: ICPConfig, country: str, countries: list[str] | None = None) -> bool:
    """True only when strict geography is on and the country is known and not a target."""
    return cfg.strict_geography and in_target_countries(country, countries or cfg.countries) is False


def assess_account(
    llm: LLMClient, cfg: ICPConfig, cand: Candidate, scraped: ScrapeResult, countries: list[str] | None = None
) -> tuple[Enrichment, Draft | None, list[str]]:
    """Returns (enrichment, draft or None, draft problems).

    No draft is kept for accounts below the threshold, or headquartered outside the target
    countries when `strict_geography` is on.
    """
    msgs = build_messages(cfg, cand, scraped, extra_task=draft_task(cfg), example=COMBINED_EXAMPLE)
    a = llm.complete_json(msgs, Assessment, max_tokens=1800)
    enr = a.enrichment()
    if enr.icp_score < cfg.min_score_for_outreach or outside_target_area(cfg, enr.country, countries):
        return enr, None, []

    draft = a.draft()
    if draft is None:  # model skipped the draft: write it with a dedicated request
        log.info("No draft in the combined reply for %s; asking separately", cand.domain)
        draft, problems = personalize_account(llm, cfg, cand, scraped, enr)
        return enr, draft, problems

    draft, problems = check_draft(draft, scraped)
    if problems:
        draft, problems = retry_draft(llm, cfg, cand, scraped, enr, draft, problems)
    return enr, draft, problems
