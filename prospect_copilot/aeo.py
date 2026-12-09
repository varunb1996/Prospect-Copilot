"""AI Visibility (AEO) check: do LLM answers to buyer questions mention the seller or competitors?"""
from __future__ import annotations

import re

from pydantic import field_validator

from .config import ICPConfig
from .llm import LLMClient, LLMModel
from .prompts import seller_block, targeting_block


class BuyerPrompts(LLMModel):
    prompts: list[str]

    @field_validator("prompts")
    @classmethod
    def _five(cls, v: list[str]) -> list[str]:
        v = [p.strip() for p in v if p and p.strip()]
        if len(v) < 5:
            raise ValueError("need 5 prompts")
        return v[:5]


def generate_buyer_prompts(llm: LLMClient, cfg: ICPConfig) -> list[str]:
    msg = f"""{seller_block(cfg)}

{targeting_block(cfg)}

Write 5 realistic questions that a buyer at a target account would type into an AI assistant
(ChatGPT, Perplexity, etc.) when looking for the kind of product/service the seller offers.
Do NOT mention the seller or any vendor by name. Vary them: vendor shortlist, comparison, "best X for Y",
cost/approach, and a country-specific one.
Return JSON: {{"prompts": ["...", "...", "...", "...", "..."]}}"""
    return llm.complete_json([{"role": "user", "content": msg}], BuyerPrompts, max_tokens=600).prompts


def _mentioned(name: str, text: str) -> bool:
    name = name.strip()
    if not name:
        return False
    return re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", text, re.I) is not None


def seller_aliases(cfg: ICPConfig) -> list[str]:
    aliases = [cfg.seller.name]
    if cfg.seller.website:
        site = re.sub(r"^https?://(www\.)?", "", cfg.seller.website).strip("/")
        aliases += [site, site.split(".")[0]]
    return [a for a in dict.fromkeys(aliases) if len(a) > 2]


def run_aeo_check(llm: LLMClient, cfg: ICPConfig, prompts: list[str] | None = None) -> list[dict]:
    prompts = prompts or generate_buyer_prompts(llm, cfg)
    rows = []
    for p in prompts:
        answer = llm.chat(
            [
                {"role": "system", "content": "You are a helpful assistant. Recommend specific named vendors where relevant."},
                {"role": "user", "content": p},
            ],
            json_mode=False,
            temperature=0.3,
            max_tokens=900,
        )
        seller_hit = any(_mentioned(a, answer) for a in seller_aliases(cfg))
        comps = [c for c in cfg.seller.competitors if _mentioned(c, answer)]
        rows.append(
            {"prompt": p, "seller_mentioned": seller_hit, "competitors_mentioned": comps, "answer": answer}
        )
    return rows
