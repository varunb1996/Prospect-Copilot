"""ENRICH + SCORE: one LLM call per account returning validated JSON."""
from __future__ import annotations

import re
from typing import Any

from pydantic import Field, field_validator

from .config import ICPConfig
from .llm import LLMClient, LLMModel
from .models import Candidate, ScrapeResult
from .prompts import rubric_block, seller_block, targeting_block


class Enrichment(LLMModel):
    segment: str = ""
    country: str = ""
    est_locations: int | None = None
    multi_site: bool = False
    tech_maturity_signals: list[str] = Field(default_factory=list)
    pain_points: list[str] = Field(default_factory=list)
    recent_initiatives: list[str] = Field(default_factory=list)
    score_breakdown: dict[str, int] = Field(default_factory=dict)
    icp_score: int = Field(..., description="0-100")
    score_reason: str = ""

    @field_validator("est_locations", mode="before")
    @classmethod
    def _parse_locations(cls, v: Any) -> Any:
        if isinstance(v, str):  # "70+", "about 12", "unknown"
            m = re.search(r"\d[\d,]*", v)
            return int(m.group().replace(",", "")) if m else None
        return v

    @field_validator("icp_score", mode="before")
    @classmethod
    def _clamp(cls, v: Any) -> Any:
        try:
            return max(0, min(100, int(round(float(v)))))
        except (TypeError, ValueError):
            return v

    @field_validator("score_breakdown", mode="before")
    @classmethod
    def _breakdown(cls, v: Any) -> Any:
        if isinstance(v, list):  # [{"criterion": "...", "points": 10}]
            return {str(i.get("criterion")): int(i.get("points", 0)) for i in v if isinstance(i, dict)}
        if isinstance(v, dict):
            out = {}
            for k, x in v.items():
                try:
                    out[str(k)] = int(round(float(x)))
                except (TypeError, ValueError):
                    pass
            return out
        return {} if v is None else v


EXAMPLE = (
    '{"segment": "...", "country": "...", "est_locations": 12, "multi_site": true, '
    '"tech_maturity_signals": ["..."], "pain_points": ["..."], "recent_initiatives": ["..."], '
    '"score_breakdown": {"<criterion>": 0}, "icp_score": 0, "score_reason": "one or two sentences"}'
)


def build_messages(
    cfg: ICPConfig, cand: Candidate, scraped: ScrapeResult, extra_task: str = "", example: str = EXAMPLE
) -> list[dict]:
    system = (
        "You are a meticulous B2B account researcher. Use ONLY facts in the provided website text; "
        "if something is not stated, make a cautious estimate and say so in score_reason. "
        "Never invent initiatives. Output one JSON object and nothing else."
    )
    user = f"""{seller_block(cfg)}

{targeting_block(cfg)}

{rubric_block(cfg)}

ACCOUNT: {cand.name} ({cand.domain}); found while searching segment "{cand.segment}" in {cand.country or 'unknown'}.

WEBSITE TEXT (each page starts with [SOURCE: url]):
\"\"\"
{scraped.combined_text()}
\"\"\"

Task: research this account for {cfg.seller.name}.
- segment: which target segment it fits best (or "Other: <industry>")
- country: headquarters country
- est_locations: estimated number of sites/branches/plants/hospitals (integer, or null if unknown)
- multi_site: true if it operates more than one physical site
- tech_maturity_signals: data/technology/digital signals seen (max 4, short)
- pain_points: likely pains relevant to what the seller offers (max 3, short, specific to this account)
- recent_initiatives: expansions, launches, programs mentioned on the site (max 3, empty list if none)
- score_breakdown: points awarded per rubric criterion
- icp_score: integer 0-100 (sum of the breakdown)
- score_reason: 1-2 sentences justifying the score
{extra_task}
Return JSON exactly in this shape: {example}"""
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def enrich_account(llm: LLMClient, cfg: ICPConfig, cand: Candidate, scraped: ScrapeResult) -> Enrichment:
    return llm.complete_json(build_messages(cfg, cand, scraped), Enrichment, max_tokens=1200)
