"""Prompt builders. Everything seller-specific comes from the ICP config."""
from __future__ import annotations

from .config import ICPConfig


def seller_block(cfg: ICPConfig) -> str:
    s = cfg.seller
    return (
        f"SELLER: {s.name}\n"
        f"WHAT THEY SELL: {s.description.strip()}\n"
        f"VALUE PROPOSITION: {s.value_proposition.strip()}"
    )


def rubric_block(cfg: ICPConfig) -> str:
    lines = [f"- {r.criterion} (up to {r.weight} pts): {r.description}".rstrip(": ") for r in cfg.scoring_rubric]
    total = cfg.rubric_total
    scale = "" if total == 100 else f"\nThe weights sum to {total}; scale the total to 0-100."
    return "SCORING RUBRIC (award points per criterion, icp_score = sum):\n" + "\n".join(lines) + scale


def targeting_block(cfg: ICPConfig) -> str:
    return (
        f"TARGET SEGMENTS: {', '.join(s.name for s in cfg.segments)}\n"
        f"TARGET COUNTRIES: {', '.join(cfg.countries)}"
    )
