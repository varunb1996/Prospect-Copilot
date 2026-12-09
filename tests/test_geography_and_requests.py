import json

import pytest

from prospect_copilot.cache import FileCache
from prospect_copilot.config import load_config
from prospect_copilot.discover import llm_triage
from prospect_copilot.geo import in_target_countries, normalize_country
from prospect_copilot.ledger import Ledger
from prospect_copilot.llm import LLMClient
from prospect_copilot.models import Candidate, Page, ScrapeResult
from prospect_copilot.pipeline import Pipeline

TARGETS = ["India", "New Zealand", "US"]


# ------------------------------------------------------------------ country matching
@pytest.mark.parametrize("name, expected", [
    ("United States", True), ("USA", True), ("United States of America", True), ("U.S.", True),
    ("india", True), ("Aotearoa New Zealand", True), ("NZ", True), ("Auckland, New Zealand", True),
    ("Malaysia", False), ("Australia", False), ("Japan", False), ("United Kingdom", False),
    ("", None), ("Unknown", None), ("global", None),
])
def test_in_target_countries(name, expected):
    assert in_target_countries(name, TARGETS) is expected


def test_normalize_country_aliases():
    assert normalize_country("UK") == normalize_country("Great Britain") == "united kingdom"
    assert normalize_country("The United States") == "united states"


# ------------------------------------------------------------------ fakes
class FakeLLM(LLMClient):
    """Returns canned JSON replies in order and counts requests."""

    def __init__(self, replies, tmp_path):
        super().__init__(model="fake:free", fallbacks=[], api_key="x", cache=FileCache("llm", root=tmp_path))
        self.replies = [r if isinstance(r, str) else json.dumps(r) for r in replies]

    def _call_model(self, model, messages, json_mode, temperature, max_tokens):
        self.calls += 1
        return self.replies.pop(0)


PAGE_TEXT = "HCG runs 22 cancer centres across India and recently opened a centre in Nairobi."
PAGES = [Page(url="https://www.hcghospitals.com/", kind="home", text=PAGE_TEXT)]


class FakeScraper:
    def scrape(self, domain):
        return ScrapeResult(domain=domain, pages=PAGES)


def assessment(country="India", score=90, with_draft=True):
    a = {
        "segment": "Multi-site hospital groups", "country": country, "est_locations": 22, "multi_site": True,
        "tech_maturity_signals": [], "pain_points": ["fragmented reporting"], "recent_initiatives": [],
        "score_breakdown": {}, "icp_score": score, "score_reason": "Large multi-site group.",
        "first_line": "", "email_body": "", "cited_fact": "", "source_url": "",
    }
    if with_draft:
        a.update(
            first_line="HCG runs 22 cancer centres across India.",
            email_body="Reporting across 22 centres is hard to keep consistent. We unify site data in one platform. Open to a 20-minute call?",
            cited_fact="HCG runs 22 cancer centres across India",
            source_url="https://www.hcghospitals.com/",
        )
    return a


def run_one(tmp_path, replies, cand_country="India"):
    cfg = load_config()
    llm = FakeLLM(replies, tmp_path)
    pipe = Pipeline(cfg, ledger=Ledger(tmp_path / "t.db"), llm=llm, scraper=FakeScraper(), searcher=object())
    cand = Candidate(name="HCG Hospitals", domain="hcghospitals.com", segment="Multi-site hospital groups", country=cand_country)
    counted = pipe.process(cand)
    return pipe, llm, counted


# ------------------------------------------------------------------ fewer requests
def test_score_and_draft_in_one_request(tmp_path):
    pipe, llm, counted = run_one(tmp_path, [assessment()])
    row = pipe.ledger.get("hcghospitals.com")
    assert llm.calls == 1                         # was 2 before (score, then draft)
    assert counted and row["status"] == "drafted"
    assert row["first_line"].startswith("HCG runs 22")
    assert row["fact_source_url"] == "https://www.hcghospitals.com/"


def test_missing_draft_falls_back_to_second_request(tmp_path):
    draft = {k: assessment()[k] for k in ("first_line", "email_body", "cited_fact", "source_url")}
    pipe, llm, _ = run_one(tmp_path, [assessment(with_draft=False), draft])
    assert llm.calls == 2
    assert pipe.ledger.get("hcghospitals.com")["status"] == "drafted"


def test_below_threshold_needs_one_request_and_no_draft(tmp_path):
    pipe, llm, counted = run_one(tmp_path, [assessment(score=40, with_draft=False)])
    row = pipe.ledger.get("hcghospitals.com")
    assert llm.calls == 1 and counted
    assert row["status"] == "scored" and not row["first_line"]


# ------------------------------------------------------------------ strict geography
def test_outside_country_is_scored_but_not_drafted_or_counted(tmp_path):
    pipe, llm, counted = run_one(tmp_path, [assessment(country="Malaysia")])
    row = pipe.ledger.get("hcghospitals.com")
    assert llm.calls == 1
    assert counted is False                       # pipeline will try a spare company instead
    assert row["status"] == "scored" and not row["first_line"]
    assert row["score_reason"].startswith("Outside target countries (headquartered in Malaysia)")
    assert pipe.stats.outside_area == 1


def test_strict_geography_can_be_switched_off(tmp_path):
    cfg = load_config().model_copy(update={"strict_geography": False})
    llm = FakeLLM([assessment(country="Malaysia")], tmp_path)
    pipe = Pipeline(cfg, ledger=Ledger(tmp_path / "t.db"), llm=llm, scraper=FakeScraper(), searcher=object())
    assert pipe.process(Candidate(name="IHH", domain="ihhhealthcare.com", segment="x", country="India"))
    assert pipe.ledger.get("ihhhealthcare.com")["status"] == "drafted"


def test_triage_drops_companies_headquartered_elsewhere(tmp_path):
    cfg = load_config()
    pool = [
        Candidate(name="HCG", domain="hcghospitals.com", country="India"),
        Candidate(name="IHH", domain="ihhhealthcare.com", country="India"),
        Candidate(name="Unknown HQ", domain="example-hospitals.com", country="US"),
    ]
    reply = {"results": [
        {"index": 0, "is_target_company": True, "company_name": "HCG Hospitals", "country": "India"},
        {"index": 1, "is_target_company": True, "company_name": "IHH Healthcare", "country": "Malaysia"},
        {"index": 2, "is_target_company": True, "company_name": "Example Hospitals", "country": ""},
    ]}
    kept = llm_triage(FakeLLM([reply], tmp_path), cfg, cfg.segments[0], pool, TARGETS)
    assert [c.domain for c in kept] == ["hcghospitals.com", "example-hospitals.com"]  # unknown HQ is kept
